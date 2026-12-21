"""Проверки Васи E на виртуальных часах и Pygame без окна."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

import pygame as pg
from core.states import AssistantState as State
from face.adapter import EMOTIONS, FaceAdapter
from face.character import ART, Actor
from face.motion import POSES, SHAPES, Motion
from face.runner import FaceRunner
from protocol_events import FaceEventDispatcher
from statusbar import StatusModel

from protocol import Direction, Tts, TtsState
from protocol.animation import EMOTIONS as SUPPORTED

HINT = {"id": 1, "gesture": "shrug", "emotion": "sarcastic", "intensity": 1}


class MotionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.now = 0.0
        self.face = FaceAdapter(clock=lambda: self.now, animation_enabled=True, visemes_enabled=True)
        self.motion = Motion()

    def sample(self, now: float):
        self.now = now
        return self.motion.sample(self.face.snapshot(), now)

    def test_fps_and_dropped_frames(self) -> None:
        results = []
        for fps in (5, 30, 60, None):
            self.now = 0.0
            face = FaceAdapter(clock=lambda: self.now)
            motion = Motion()
            motion.sample(face.snapshot(), 0.0)
            self.now = 0.1
            face.set_state(State.THINKING)
            if fps:
                for i in range(1, fps):
                    t = i / fps
                    if t >= 0.1:
                        motion.sample(face.snapshot(), t)
            results.append(motion.sample(face.snapshot(), 1.0))
        self.assertEqual(results, [results[0]] * len(results))
        self.assertEqual(results[0].gesture, "chin")

    def test_interrupted_stop_and_reconnect(self) -> None:
        d = FaceEventDispatcher(self.face, initial=State.IDLE)

        def send(state, **kwargs):
            d.on_message(Tts("s", state, **kwargs), Direction.SERVER_TO_CLIENT)

        send(TtsState.START)
        send(TtsState.SENTENCE_START, text="Первая.", direction=HINT)
        self.face.set_articulation(0.8, "round")
        self.sample(0)
        self.assertEqual(self.sample(0.6).lift, 1)
        send(TtsState.STOP, interrupted=True)
        self.face.set_direction(dict(HINT, id=2))
        self.face.set_articulation(1, "wide")
        snap = self.face.snapshot()
        self.assertIsNone(snap.direction)
        self.assertIsNone(snap.viseme)
        self.assertIsNone(snap.caption)
        self.assertEqual(self.sample(0.6).lift, 1)
        self.assertEqual(self.sample(0.91).expression, POSES["interrupted"])
        self.assertEqual(self.sample(1.0).gesture, "none")
        send(TtsState.START)
        self.face.set_direction(HINT)
        self.assertIsNone(self.face.snapshot().direction)
        d.on_disconnect()
        self.face.set_state(State.SPEAKING)
        self.face.set_direction(HINT)
        self.assertEqual(self.face.snapshot().direction.sentence_id, 1)

    def test_duplicate_hint_does_not_cancel_gesture_or_repeat_it(self) -> None:
        self.face.set_state(State.SPEAKING)
        self.face.set_emotion("sarcastic")
        self.sample(0)
        self.sample(0.1)
        self.face.set_direction(HINT)
        self.sample(0.2)
        self.assertEqual(self.sample(0.6).lift, 1)
        self.face.set_direction(dict(HINT, gesture="cross"))
        self.assertEqual(self.sample(0.8).gesture, "shrug")
        for i in range(1, 1200):
            self.assertEqual(self.sample(2 + i * 0.1).gesture, "none")

    def test_mute_and_disconnect_lower_hand(self) -> None:
        self.face.set_state(State.LISTENING)
        self.sample(0)
        self.assertEqual(self.sample(0.5).lift, 1)
        self.face.set_muted(True)
        self.assertGreater(self.sample(0.5).lift, 0)
        self.assertEqual(self.sample(0.81).light, "off")
        self.assertEqual(self.sample(0.82).lift, 0)
        self.face.set_muted(False)
        self.face.set_state(State.THINKING)
        self.sample(0.91)
        self.assertEqual(self.sample(1.6).gesture, "chin")
        self.face.set_state(State.OFFLINE)
        self.sample(1.6)
        self.assertEqual(self.sample(2.0).gesture, "none")
        self.assertEqual(self.sample(2.0).blink, 1)

    def test_idle_and_blink_preserve_emotion(self) -> None:
        self.face.set_emotion("smug")
        self.sample(0)
        self.face.blink()
        self.sample(0.4)
        pose = self.sample(0.47)
        self.assertEqual(pose.blink, 1)
        self.assertEqual(pose.expression, POSES["smug"])
        self.assertEqual(self.sample(33).expression, POSES["bored"])
        self.assertEqual(self.sample(91).expression, POSES["sleep"])
        self.face.set_state(State.LISTENING)
        self.assertEqual(self.sample(91.6).expression, POSES["listening"])

    def test_calm_without_gestures_and_fallback(self) -> None:
        self.motion = Motion(calm=True, gestures=False)
        self.face.set_state(State.SPEAKING)
        self.face.set_direction(HINT)
        self.face.set_articulation(0.8, None)
        self.sample(0)
        pose = self.sample(1.0)
        self.assertEqual(self.sample(3.0), pose)
        self.assertEqual(pose.gesture, "none")
        self.assertEqual(pose.mouth.width, SHAPES["open"].width)
        self.face.set_articulation(0, "wide")
        self.assertEqual(self.sample(3.01).mouth, SHAPES["closed"])

    def test_mouth_shapes_and_bad_hints(self) -> None:
        self.face.set_state(State.SPEAKING)
        self.face.set_direction(dict(HINT, gesture="reboot"))
        self.assertIsNone(self.face.snapshot().direction)
        self.face.set_direction(dict(HINT, intensity=0))
        shapes = set()
        for i, name in enumerate(SHAPES):
            self.face.set_articulation(1.0, name)
            self.sample(i)
            pose = self.sample(i + 0.1)
            self.assertEqual(pose.gesture, "none")
            self.assertEqual(pose.expression, POSES["neutral"])
            shapes.add(pose.mouth)
        self.assertEqual(len(shapes), 9)


class RenderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        pg.display.init()
        pg.font.init()
        pg.display.set_mode((1, 1))

    def test_missing_part(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            rig = json.loads((ART / "rig.json").read_text())
            del rig["parts"]["think"]
            (Path(folder) / "rig.json").write_text(json.dumps(rig))
            with self.assertRaisesRegex(ValueError, "think"):
                Actor(assets=Path(folder))

    def test_all_expressions_resize_and_bounded_cache(self) -> None:
        self.assertEqual(set(EMOTIONS), SUPPORTED)
        t = 0.0
        face = FaceAdapter(clock=lambda: t)
        r = FaceRunner(face, character=True, status=StatusModel())
        target = pg.Surface((640, 360))
        for i, name in enumerate(EMOTIONS):
            t = i * 3.0
            face.set_emotion(name)
            r.draw_frame(target, face.snapshot(), t, 1 / 30)
            r.draw_frame(target, face.snapshot(), t + 0.7, 1 / 30)
        for state in State:
            t += 1.0
            face.set_state(state)
            r.draw_frame(target, face.snapshot(), t + 0.6, 1 / 30)
        face.set_state(State.IDLE)
        for angle in range(50):
            r._renderer._hand(target, "think", pg.Vector2(500, 500), angle, 0.5)
        self.assertEqual(len(r._renderer._hands), 18)
        face.set_caption("Проверка субтитров")
        for size in ((1280, 720), (1920, 1080)):
            target = pg.Surface(size)
            r.draw_frame(target, face.snapshot(), t + 1, 1 / 30)
            self.assertIsNotNone(r._caption_surface)
            point = size[0] // 2, size[1] // 2
            light = sum(target.get_at(point)[:3])
            face.set_brightness(40)
            r.draw_frame(target, face.snapshot(), t + 1, 1 / 30)
            self.assertLess(sum(target.get_at(point)[:3]), light)
            self.assertLessEqual(len(r._renderer._hands), 1)
            face.set_brightness(100)
