"""Миниатюра камеры на синтетических JPEG без устройства и файлов."""

import os
import sys
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

import pygame as pg
from face.adapter import FaceAdapter
from face.runner import FaceRunner
from statusbar import StatusModel


def camera_frame() -> bytes:
    image = pg.Surface((640, 480))
    for x, y, color in ((0, 0, "red"), (608, 0, "green"),
                        (0, 448, "blue"), (608, 448, "white")):
        image.fill(color, (x, y, 32, 32))
    out = BytesIO()
    pg.image.save(image, out, "camera.jpg")
    return out.getvalue()


class CameraPreviewTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        pg.display.init()
        pg.font.init()
        pg.display.set_mode((1, 1))

    def setUp(self) -> None:
        self.face = FaceAdapter()
        self.runner = FaceRunner(self.face, status=StatusModel())
        self.frame = camera_frame()

    def test_full_frame_below_status_bar_and_removal(self) -> None:
        screen = pg.Surface((1920, 1080))
        area = self.runner._face_area(screen)
        with patch("face.runner.vision") as vision:
            vision.sample.return_value = (True, None)
            vision.preview.side_effect = [None, self.frame, None]
            self.runner.draw_frame(screen, self.face.snapshot(), 0, 1 / 30)
            background = area.get_at((26, 26))
            self.runner.draw_frame(screen, self.face.snapshot(), 1, 1 / 30)
            # Отступ 16, рамка 2, внутри все четыре угла кадра 320x240.
            for x, y, color in ((26, 26, "red"), (330, 26, "green"),
                                (26, 250, "blue"), (330, 250, "white")):
                with self.subTest(color=color):
                    actual = area.get_at((x, y))
                    self.assertLess(max(abs(a - b) for a, b in zip(actual, pg.Color(color))), 8)
            self.assertEqual(area.get_at((16, 16)), area.get_at((339, 259)))
            self.runner.draw_frame(screen, self.face.snapshot(), 2, 1 / 30)
            self.assertEqual(area.get_at((26, 26)), background)

    def test_cache_repaint_brightness_and_resize(self) -> None:
        area = pg.Surface((1920, 1080))
        with patch("pygame.image.load", wraps=pg.image.load) as load:
            for _ in range(2):
                area.fill("black")
                self.runner._draw_preview(area, self.frame, 100)
                self.assertGreater(area.get_at((26, 26)).r, 245)
            self.assertEqual(load.call_count, 1)
            self.runner._draw_preview(area, self.frame, 50)
            self.assertAlmostEqual(area.get_at((26, 26)).r, 127, delta=3)
            small = pg.Surface((640, 360))
            self.runner._draw_preview(small, self.frame, 50)
            self.assertAlmostEqual(small.get_at((123, 93)).b, 127, delta=3)
            self.assertEqual(small.get_at((160, 90)), pg.Color("black"))

    def test_waiting_window_never_keeps_last_camera_image(self) -> None:
        area = pg.Surface((1920, 1080))
        self.runner._draw_preview(area, self.frame, 100)
        self.runner._draw_preview(area, None, 100, waiting=True)
        self.assertEqual(area.get_at((26, 26))[:3], (11, 22, 32))
        self.assertIsNone(self.runner._preview_frame)
        self.runner._draw_preview(area, None, 100)
        self.assertIsNone(self.runner._preview_surface)
        self.runner._draw_preview(area, None, 100, waiting=True)
        self.assertIsNotNone(self.runner._preview_surface)

    def test_invalid_frame_clears_preview_and_next_frame_recovers(self) -> None:
        area = pg.Surface((1920, 1080))
        bad = b"\xff\xd8\xff\xd9"
        with patch("pygame.image.load", wraps=pg.image.load) as load:
            for frame in (self.frame, bad, bad, self.frame, None, self.frame):
                area.fill("black")
                self.runner._draw_preview(area, frame, 100)
                self.assertEqual(area.get_at((26, 26)).r > 245, frame is self.frame)
            self.assertEqual(load.call_count, 4)
