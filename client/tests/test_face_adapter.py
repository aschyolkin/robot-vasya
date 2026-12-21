from __future__ import annotations

import os
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

from core.states import AssistantState  # noqa: E402
from face.adapter import (CAPTION_QUEUE, EMOTIONS, EMOTION_MAP, MIN_CAPTION_S,  # noqa: E402
                          STATE_FACE, FaceAdapter, resolve_caption, resolve_face_emotion)


class FakeClock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


class AdapterTest(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = FakeClock()
        self.a = FaceAdapter(clock=self.clock)

    def test_start_idle_neutral(self) -> None:
        snap = self.a.snapshot()
        self.assertIs(snap.state, AssistantState.IDLE)
        self.assertEqual(resolve_face_emotion(snap, self.clock.t), "neutral")

    def test_unknown_emotion_is_neutral(self) -> None:
        with self.assertLogs("face.adapter", level="WARNING"):
            self.a.set_emotion("grumpy-xyz")
        self.assertEqual(self.a.snapshot().emotion, "neutral")

    def test_emotion_names_exist_in_renderer(self) -> None:
        from face.robot import EMOTIONS as FACE_EMOTIONS
        from face.adapter import STATE_FACE
        for name in list(EMOTION_MAP.values()) + list(STATE_FACE.values()):
            self.assertIn(name, FACE_EMOTIONS)

    def test_mouth_clamped(self) -> None:
        for raw, expected in ((-1, 0.0), (0.4, 0.4), (7, 1.0), (float("nan"), 0.0), ("x", 0.0)):
            self.a.set_mouth_level(raw)  # type: ignore[arg-type]
            self.assertEqual(self.a.snapshot().mouth_level, expected)

    def test_state_has_priority(self) -> None:
        self.a.set_emotion("happy")
        for state, face in ((AssistantState.LISTENING, "listening"),
                            (AssistantState.THINKING, "processing"),
                            (AssistantState.SPEAKING, "speaking")):
            self.a.set_state(state)
            self.assertEqual(resolve_face_emotion(self.a.snapshot(), self.clock.t), face)
        self.a.set_state("idle")
        self.assertEqual(resolve_face_emotion(self.a.snapshot(), self.clock.t), "happy")

    def test_idle_emotion_fades(self) -> None:
        self.a.set_emotion("angry")
        self.assertEqual(resolve_face_emotion(self.a.snapshot(), self.clock.t), "angry")
        self.assertEqual(resolve_face_emotion(self.a.snapshot(), self.clock.t + 9), "neutral")

    def test_error_then_neutral(self) -> None:
        self.a.set_state(AssistantState.ERROR)
        snap = self.a.snapshot()
        self.assertEqual(resolve_face_emotion(snap, self.clock.t + 1), "error")
        self.assertEqual(resolve_face_emotion(snap, self.clock.t + 3), "neutral")

    def test_mouth_reset_outside_speaking(self) -> None:
        self.a.set_state(AssistantState.SPEAKING)
        self.a.set_mouth_level(0.8)
        self.a.set_state(AssistantState.IDLE)
        self.assertEqual(self.a.snapshot().mouth_level, 0.0)

    def test_blink_consumed_once(self) -> None:
        self.a.blink()
        self.assertTrue(self.a.snapshot().blink)
        self.assertFalse(self.a.snapshot().blink)

    def test_caption_normalized(self) -> None:
        self.a.set_caption("  привет \n  мир ")
        self.assertEqual(self.a.snapshot().caption, "привет мир")
        self.a.set_caption("   ")
        self.clock.t += MIN_CAPTION_S
        self.assertIsNone(self.a.snapshot().caption)
        self.a.set_caption("x" * 1000)
        self.assertEqual(len(self.a.snapshot().caption or ""), 300)

    def test_caption_order_kept(self) -> None:
        # stt и первое предложение пришли в одном кадре — оба должны быть показаны по очереди
        self.a.set_caption("вопрос")
        self.a.set_caption("ответ")
        self.a.clear_caption()
        self.assertEqual(self.a.snapshot().caption, "вопрос")
        self.clock.t += MIN_CAPTION_S / 2
        self.assertEqual(self.a.snapshot().caption, "вопрос")
        self.clock.t += MIN_CAPTION_S / 2 + 0.01
        self.assertEqual(self.a.snapshot().caption, "ответ")
        self.clock.t += MIN_CAPTION_S
        self.assertIsNone(self.a.snapshot().caption)

    def test_caption_queue_bounded(self) -> None:
        self.a.set_caption("текущий")
        for i in range(CAPTION_QUEUE + 5):
            self.a.set_caption(f"c{i}")
        shown = []
        for _ in range(CAPTION_QUEUE + 3):
            self.clock.t += MIN_CAPTION_S
            shown.append(self.a.snapshot().caption)
        # самые старые ожидающие выброшены, последние CAPTION_QUEUE сохранены по порядку
        expected = [f"c{i}" for i in range(5, CAPTION_QUEUE + 5)]
        self.assertEqual(shown[:CAPTION_QUEUE], expected)

    def test_clear_caption_flush(self) -> None:
        for text in ("a", "b", "c"):
            self.a.set_caption(text)
        self.a.clear_caption(flush=True)
        self.assertIsNone(self.a.snapshot().caption)
        self.clock.t += 10
        self.assertIsNone(self.a.snapshot().caption)

    def test_connection_states(self) -> None:
        self.a.set_caption("старый субтитр")
        for state, face in ((AssistantState.CONNECTING, "processing"),
                            (AssistantState.OFFLINE, "sleep")):
            self.a.set_state(state)
            snap = self.a.snapshot()
            self.assertEqual(resolve_face_emotion(snap, self.clock.t), face)
            self.assertIn(resolve_caption(snap), ("Подключаюсь к серверу…", "Нет связи с сервером"))
        self.a.set_state(AssistantState.OFFLINE)
        self.assertEqual(resolve_caption(self.a.snapshot()), "Нет связи с сервером")

    def test_every_state_has_face(self) -> None:
        for state in AssistantState:
            if state is not AssistantState.IDLE:
                self.assertIn(state, STATE_FACE)

    def test_bad_state_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.a.set_state("DANCING")

    def test_concurrent_writers(self) -> None:
        def writer(n: int) -> None:
            for i in range(2000):
                self.a.set_mouth_level(i / 2000)
                self.a.set_emotion(EMOTIONS[(i + n) % len(EMOTIONS)])
                self.a.set_state(list(AssistantState)[i % 5])

        threads = [threading.Thread(target=writer, args=(n,)) for n in range(4)]
        for t in threads:
            t.start()
        for _ in range(500):
            self.a.snapshot()
        for t in threads:
            t.join()
        snap = self.a.snapshot()
        self.assertIn(snap.emotion, EMOTIONS)
        self.assertTrue(0.0 <= snap.mouth_level <= 1.0)


class RunnerSmokeTest(unittest.TestCase):
    """Рендер в SDL dummy: демо и стресс отрабатывают кадры без исключений."""

    def _run(self, target, *args) -> int:
        from face.demo import start_thread
        from face.runner import FaceRunner
        adapter = FaceAdapter()
        stop = threading.Event()
        worker = start_thread(target, adapter, stop, *args)
        try:
            frames = FaceRunner(adapter, fps=200, windowed=True, max_frames=150).run()
        finally:
            stop.set()
            worker.join(timeout=2)
        return frames

    def test_demo_frames(self) -> None:
        from face.demo import run_demo
        self.assertEqual(self._run(run_demo), 150)

    def test_stress_frames(self) -> None:
        from face.demo import run_stress
        self.assertEqual(self._run(run_stress, 5000), 150)

    def test_close_stops_loop(self) -> None:
        from face.runner import FaceRunner
        adapter = FaceAdapter()
        frames = FaceRunner(adapter, windowed=True, max_frames=1000,
                            on_frame=lambda n: n == 3 and adapter.close()).run()
        self.assertEqual(frames, 3)

    def test_resolve_display(self) -> None:
        from unittest import mock
        from face.runner import resolve_display
        self.assertEqual(resolve_display("kms", True), "kms")
        self.assertEqual(resolve_display("auto", True), "sdl")
        with mock.patch.dict(os.environ, {"DISPLAY": "", "WAYLAND_DISPLAY": "",
                                          "SDL_VIDEODRIVER": "kmsdrm"}), \
                mock.patch("os.path.exists", return_value=True):
            self.assertEqual(resolve_display("auto", False), "kms")
        with mock.patch.dict(os.environ, {"DISPLAY": ":0"}):
            self.assertEqual(resolve_display("auto", False), "sdl")
        with mock.patch.dict(os.environ, {"DISPLAY": "", "WAYLAND_DISPLAY": "",
                                          "SDL_VIDEODRIVER": "dummy"}):
            self.assertEqual(resolve_display("auto", False), "sdl")
        with self.assertRaises(ValueError):
            resolve_display("x11", False)

    def test_kms_pick_mode(self) -> None:
        from face.kms import DRM_MODE_TYPE_PREFERRED, KmsDisplay, ModeInfo
        def m(w, h, hz, clock, typ=0):
            return ModeInfo(hdisplay=w, vdisplay=h, vrefresh=hz, clock=clock, type=typ)
        modes = [m(1920, 1080, 60, 148500, DRM_MODE_TYPE_PREFERRED), m(1280, 720, 50, 74250),
                 m(1280, 720, 60, 74176), m(1280, 720, 60, 74250)]
        best = KmsDisplay._pick_mode(modes, (1280, 720))
        self.assertEqual((best.hdisplay, best.vrefresh, best.clock), (1280, 60, 74250))
        with self.assertLogs("face.kms", "WARNING"):
            fallback = KmsDisplay._pick_mode(modes, (1366, 768))
        self.assertEqual(fallback.hdisplay, 1920)

    def test_caption_wrap_cyrillic(self) -> None:
        import pygame
        from face.runner import wrap_text
        pygame.font.init()
        font = pygame.font.Font(None, 40)
        lines = wrap_text("очень длинный русский субтитр " * 20, font, 600)
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[-1].endswith("…"))
        self.assertTrue(all(font.size(l)[0] <= 600 for l in lines))


if __name__ == "__main__":
    unittest.main()
