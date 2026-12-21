"""Зрительное внимание персонажа E без камеры, сети и реального времени."""

import os
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

import pygame as pg
from core.states import AssistantState as State
from face.adapter import FaceAdapter
from face.motion import Motion, POSES
from face.runner import FaceRunner
from statusbar import StatusModel


class AttentionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.face = FaceAdapter(clock=lambda: 0.0)
        self.snap = self.face.snapshot()
        self.motion = Motion(calm=True)
        self.rest = self.motion.sample(self.snap, 0)

    def test_wakes_and_restarts_idle_timer_without_voice_activation(self) -> None:
        self.assertEqual(self.motion.sample(self.snap, 91).expression, POSES["sleep"])
        for now in (92, 92.5, 200):
            pose = self.motion.sample(self.snap, now, target=(0.5, 0.5))
        self.assertEqual(pose.blink, 0)
        self.assertEqual(pose.expression.sleep, 0)
        self.assertIs(self.face.snapshot().state, State.IDLE)
        for now, name in ((231, "neutral"), (233, "bored"), (289, "bored"), (291, "sleep")):
            with self.subTest(now=now):
                self.assertEqual(self.motion.sample(self.snap, now).expression, POSES[name])

    def test_mirrored_gaze_head_turn_and_smooth_release(self) -> None:
        left = self.motion.sample(self.snap, 1, target=(1.0, 0.0))
        self.assertLess(left.gaze[0], 0)
        self.assertLess(left.gaze[1], 0)
        self.assertLess(left.expression.yaw, 0)
        self.assertGreater(left.lid_lift, 0)
        self.assertEqual(left.opening, self.rest.opening)
        target = (0.0, 1.0)
        moving = self.motion.sample(self.snap, 1.03, target=target)
        self.assertLess(left.gaze[0], moving.gaze[0])
        self.assertLess(moving.gaze[0], 0)
        right = self.motion.sample(self.snap, 2, target=target)
        self.assertGreater(right.gaze[0], 0)
        self.assertGreater(right.gaze[1], 0)
        self.assertGreater(right.expression.yaw, 0)
        fading = self.motion.sample(self.snap, 2.03)
        self.assertLess(self.rest.gaze[0], fading.gaze[0])
        self.assertLess(fading.gaze[0], right.gaze[0])
        self.assertEqual(self.motion.sample(self.snap, 5), self.rest)

    def test_same_tracking_at_different_frame_rates(self) -> None:
        target = (0.15, 0.85)
        reference = self.motion.sample(self.snap, 1, target=target)
        for fps in (5, 30, 60):
            with self.subTest(fps=fps):
                motion = Motion(calm=True)
                motion.sample(self.snap, 0)
                for frame in range(1, fps + 1):
                    pose = motion.sample(self.snap, frame / fps, target=target)
                self.assertAlmostEqual(pose.gaze[0], reference.gaze[0])
                self.assertAlmostEqual(pose.expression.yaw, reference.expression.yaw)


class CameraStatusTest(unittest.TestCase):
    def test_one_read_per_frame_and_cache_by_state_only(self) -> None:
        pg.display.init()
        pg.font.init()
        pg.display.set_mode((1, 1))
        face = FaceAdapter(clock=lambda: 0.0)
        runner = FaceRunner(face, character=True, calm=True, status=StatusModel())
        screen = pg.Surface((640, 360))
        samples = [None, (False, (0.1, 0.2)), (True, None), (True, (0.1, 0.2)), (True, (0.8, 0.9))]
        bars = []
        now = time.localtime(0)
        with patch("face.runner.vision") as vision, patch("face.runner.time.localtime", return_value=now):
            vision.sample.side_effect = samples
            for i in range(len(samples)):
                runner.draw_frame(screen, face.snapshot(), i, 1 / 30)
                bars.append(runner._bar()._surface)
                if i == 1:
                    self.assertEqual(runner._motion.sample(face.snapshot(), i).expression, POSES["neutral"])
            self.assertEqual(vision.sample.call_count, len(samples))
        self.assertEqual(len({pg.image.tobytes(bar, "RGB") for bar in bars}), 4)
        self.assertIs(bars[-1], bars[-2])
        self.assertIs(face.snapshot().state, State.IDLE)
