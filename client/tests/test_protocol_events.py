"""Диспетчер событий протокола -> лицо и mock event player (--replay)."""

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
from face.adapter import MIN_CAPTION_S, FaceAdapter, resolve_caption, resolve_face_emotion  # noqa: E402
from protocol import Abort, Direction, Event, Listen, ListenMode, ListenState, from_dict  # noqa: E402
from protocol_events import FaceEventDispatcher  # noqa: E402

S = AssistantState
S2C = Direction.SERVER_TO_CLIENT
SID = "sess-0001"


class FakeClock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


def srv(**fields):
    return from_dict({"session_id": SID, **fields}, S2C)


HELLO = {"type": "hello", "transport": "websocket", "session_id": SID,
         "audio_params": {"format": "opus", "sample_rate": 24000, "channels": 1,
                          "frame_duration": 60}}


class DispatcherTest(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = FakeClock()
        self.a = FaceAdapter(clock=self.clock)
        self.d = FaceEventDispatcher(self.a, initial=S.CONNECTING)

    def snap(self):
        return self.a.snapshot()

    def connect(self) -> None:
        self.d.on_message(from_dict(HELLO, S2C), S2C)

    def test_manual_cycle(self) -> None:
        self.connect()
        self.assertIs(self.snap().state, S.IDLE)
        self.d.on_message(Listen(SID, ListenState.START, ListenMode.MANUAL),
                          Direction.CLIENT_TO_SERVER)
        self.assertIs(self.snap().state, S.LISTENING)
        self.d.on_message(Listen(SID, ListenState.STOP), Direction.CLIENT_TO_SERVER)
        self.assertIs(self.snap().state, S.THINKING)
        self.d.on_message(srv(type="stt", text="Какая погода?"), S2C)
        self.assertEqual(self.snap().caption, "Какая погода?")
        self.d.on_message(srv(type="llm", emotion="happy"), S2C)
        self.assertEqual(self.snap().emotion, "happy")
        self.d.on_message(srv(type="tts", state="start"), S2C)
        self.d.on_message(srv(type="tts", state="sentence_start", text="Солнечно."), S2C)
        self.d.on_audio_level(0.7)
        snap = self.snap()
        self.assertIs(snap.state, S.SPEAKING)
        self.assertEqual(snap.mouth_level, 0.7)
        self.assertEqual(snap.caption, "Какая погода?")  # stt ещё держится MIN_CAPTION_S
        self.clock.t += MIN_CAPTION_S
        self.assertEqual(self.snap().caption, "Солнечно.")
        self.d.on_message(srv(type="tts", state="stop"), S2C)
        self.clock.t += MIN_CAPTION_S
        snap = self.snap()
        self.assertIs(snap.state, S.IDLE)
        self.assertEqual(snap.mouth_level, 0.0)
        self.assertIsNone(snap.caption)
        self.assertEqual(resolve_face_emotion(snap, self.clock.t), "happy")

    def test_disconnect_shows_offline(self) -> None:
        self.connect()
        self.d.on_message(srv(type="stt", text="x"), S2C)
        self.d.on_disconnect()
        snap = self.snap()
        self.assertIs(snap.state, S.OFFLINE)
        self.assertIsNone(snap.caption)
        self.assertEqual(resolve_caption(snap), "Нет связи с сервером")
        self.assertEqual(resolve_face_emotion(snap, self.clock.t), "sleep")
        self.d.on_event(Event.CONNECT)
        self.assertIs(self.snap().state, S.CONNECTING)
        self.connect()
        self.assertIs(self.snap().state, S.IDLE)

    def test_alert_is_emotion_and_text(self) -> None:
        self.connect()
        self.d.on_message(srv(type="alert", status="Ошибка", message="Сервер недоступен",
                              emotion="confused"), S2C)
        snap = self.snap()
        self.assertIs(snap.state, S.IDLE)
        self.assertEqual(snap.caption, "Ошибка: Сервер недоступен")
        self.assertEqual(resolve_face_emotion(snap, self.clock.t), "confused")

    def test_bad_and_unknown_frames_ignored(self) -> None:
        self.connect()
        with self.assertLogs("protocol_events", "WARNING") as logs:
            self.d.on_text('{"type": "tts", ')
            self.d.on_text('{"session_id":"s","type":"system","command":"reboot"}')
            self.d.on_text('{"type":"custom","payload":{"namespace":"x","event":"y"}}')
            self.d.on_text('{"type":"listen","state":"start","mode":"manual"}')  # чужое направление
        self.assertEqual(len(logs.records), 4)
        self.assertIs(self.snap().state, S.IDLE)

    def test_invalid_transition_ignored(self) -> None:
        self.connect()
        with self.assertLogs("protocol_events", "WARNING"):
            self.d.on_message(Listen(SID, ListenState.STOP), Direction.CLIENT_TO_SERVER)
        self.assertIs(self.snap().state, S.IDLE)

    def test_abort_flushes_captions(self) -> None:
        self.connect()
        self.d.on_message(srv(type="tts", state="start"), S2C)
        for text in ("раз", "два", "три"):
            self.d.on_message(srv(type="tts", state="sentence_start", text=text), S2C)
        self.d.on_message(Abort(SID, "user_cancel"), Direction.CLIENT_TO_SERVER)
        self.clock.t += 10
        snap = self.snap()
        self.assertIs(snap.state, S.IDLE)
        self.assertIsNone(snap.caption)

    def test_custom_caption_clear(self) -> None:
        self.connect()
        self.d.on_message(srv(type="stt", text="x"), S2C)
        self.d.on_message(srv(type="custom", payload={"namespace": "jarvis",
                                                      "event": "caption_clear"}), S2C)
        self.clock.t += MIN_CAPTION_S
        self.assertIsNone(self.snap().caption)

    def test_audio_level_ignored_when_idle(self) -> None:
        self.connect()
        self.d.on_audio_level(0.9)
        self.assertEqual(self.snap().mouth_level, 0.0)


class ReplayTest(unittest.TestCase):
    def test_all_scenarios_match_states(self) -> None:
        from face.replay import ReplayStats, collect, run_replay
        stats = ReplayStats()
        run_replay(FaceAdapter(), threading.Event(), speed=1000, loop=False, stats=stats)
        self.assertEqual(stats.scenarios, len(collect([])))
        self.assertGreater(stats.steps, 50)
        self.assertEqual(stats.mismatches, 0)

    def test_replay_with_renderer(self) -> None:
        from face.demo import start_thread
        from face.replay import run_replay
        from face.runner import FaceRunner
        adapter = FaceAdapter()
        stop = threading.Event()
        worker = start_thread(run_replay, adapter, stop, [], 50.0, True)
        try:
            frames = FaceRunner(adapter, fps=200, windowed=True, max_frames=200).run()
        finally:
            stop.set()
            worker.join(timeout=2)
        self.assertEqual(frames, 200)
        self.assertFalse(worker.is_alive())

    def test_main_rejects_bad_scenario(self) -> None:
        import importlib.util
        import tempfile
        # не «import main»: в sys.path есть и jarvis-face/main.py
        path = Path(__file__).resolve().parents[1] / "src" / "main.py"
        spec = importlib.util.spec_from_file_location("vasya_client_main", path)
        main = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(main)
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            fh.write('{"steps": [{"server": {"type": "tts", "state": "pause"}}]}')
        try:
            with self.assertLogs(level="ERROR"):
                self.assertEqual(main.main(["--replay", fh.name, "--windowed"]), 2)
        finally:
            os.unlink(fh.name)


if __name__ == "__main__":
    unittest.main()
