"""Сверка ускорителя с Pygame GENERIC и проверка времени жизни буферов."""

import os
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import patch

import pygame as pg

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from face.transform import Engine, load_transform, start_transform


class FaceTransformTest(unittest.TestCase):
    def setUp(self):
        self.parent = pg.Surface((100, 90), pg.SRCALPHA)
        self.src = self.parent.subsurface((12, 3, 64, 78))
        self.src.fill((28, 33, 90, 145))
        pg.draw.line(self.src, (201, 43, 253, 255), (0, 77), (63, 0), 7)
        pg.draw.circle(self.src, (4, 78, 103, 0), (6, 8), 18)

    def test_disabled_or_missing(self):
        with patch.dict(os.environ, VASYA_FACE_THREADS="0"):
            self.assertIsNone(load_transform())
        with patch.object(Path, "is_file", return_value=False):
            self.assertIsNone(load_transform())

    def test_shrink_or_unsupported_format_falls_back(self):
        self.assertIsNone(start_transform(None, self.src, 4, 1.52, 1, 2))
        self.assertIsNone(start_transform(None, pg.Surface((64, 78), 0, 24), 3, 1.52, 1.5, 2))

    def test_buffers_released_before_done_callback_returns(self):
        start, done, release = Event(), Event(), Event()

        def transform(*args):
            return int(start.wait(3))

        def hold_worker(future):
            done.set()
            release.wait(3)

        with ThreadPoolExecutor(max_workers=1) as executor:
            engine = Engine(transform, 2, executor)
            dst, future = start_transform(engine, self.src, 10, 1.52, 1.5, 2)
            future.add_done_callback(hold_worker)
            start.set()
            try:
                self.assertTrue(done.wait(3))
                self.assertTrue(future.result())
                self.assertFalse(self.parent.get_locked())
                self.assertFalse(self.src.get_locked())
                self.assertFalse(dst.get_locked())
                self.parent.blit(dst, (0, 0))
            finally:
                release.set()

    def test_matches_pygame_on_padded_rows(self):
        self.addCleanup(pg.transform.set_smoothscale_backend, pg.transform.get_smoothscale_backend())
        pg.transform.set_smoothscale_backend("GENERIC")
        with patch.dict(os.environ, VASYA_FACE_THREADS="2"):
            engine = load_transform()
        if engine is None:
            self.skipTest("Сначала выполните sh deploy/build-face.sh")
        self.addCleanup(engine.executor.shutdown)
        for angle in (0, 0.01, -0.011, -19, 14.497, 19):
            for scale in (1, 1.081, 1.15):
                with self.subTest(angle=angle, scale=scale):
                    dst, future = start_transform(engine, self.src, angle, scale, 1, 1)
                    self.assertTrue(future.result(timeout=3))
                    turned = pg.transform.rotozoom(self.src, angle, 1) if abs(angle) > 0.01 else self.src
                    size = [round(i * scale) for i in turned.get_size()]
                    reference = pg.transform.smoothscale(turned, size)
                    self.assertEqual(dst.get_size(), reference.get_size())
                    self.assertTrue(bytes(dst.get_buffer()) == bytes(reference.get_buffer()))

    def test_full_hd_scene_matches_fallback(self):
        from face.adapter import FaceAdapter
        from face.character import Actor
        from face.motion import Motion

        os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
        if not pg.display.get_init():
            pg.display.init()
            self.addCleanup(pg.display.quit)
        if pg.display.get_surface() is None:
            pg.display.set_mode((1, 1))
        self.addCleanup(pg.transform.set_smoothscale_backend, pg.transform.get_smoothscale_backend())
        pg.transform.set_smoothscale_backend("GENERIC")
        with patch.dict(os.environ, VASYA_FACE_THREADS="2"):
            actor = Actor()
        engine = actor._transform
        if engine is None:
            self.skipTest("Требуется ускоритель и обычный режим сглаживания")
        self.addCleanup(engine.executor.shutdown)
        face, motion = FaceAdapter(clock=lambda: 0.0), Motion()
        surface = pg.Surface((1920, 1026), 0, 32)
        for i, state in enumerate(("LISTENING", "THINKING", "SPEAKING")):
            face.set_state(state)
            motion.sample(face.snapshot(), i)
            pose = motion.sample(face.snapshot(), i + 0.7)
            brightness = 70 if i == 1 else 100
            with patch.object(actor, "_transform", None):
                actor.paint(surface, pose, brightness)
                reference = bytes(surface.get_buffer())
            surface.fill("magenta")
            actor.paint(surface, pose, brightness)
            self.assertTrue(bytes(surface.get_buffer()) == reference, state)
