"""Лицо из PNG-слоёв: все эмоции рисуются, слои есть, размер области учитывается."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

import pygame  # noqa: E402

from face.robot import EMOTIONS, FACES, RobotFace  # noqa: E402


class RobotFaceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        pygame.display.init()

    def test_every_emotion_draws(self) -> None:
        screen = pygame.Surface((1280, 684), 0, 32)
        face = RobotFace(screen)
        for name in EMOTIONS:
            face.set_emotion(name)
            face.set_mouth_level(0.7)
            face.set_listening_level(0.5)
            face.blink()
            face.draw()
            face.draw()
        self.assertEqual(len(EMOTIONS), 23)

    def test_manifest_has_all_layers(self) -> None:
        face = RobotFace(pygame.Surface((10, 10)))
        m = face.manifest
        for spec in FACES.values():
            parts = m["emotions"][spec.base]
            for layer in parts.values():
                self.assertIn(layer, m["layers"])
        for layer in m["speak"] + ["base", "blink_eyes"]:
            self.assertIn(layer, m["layers"])

    def test_resize_and_unknown(self) -> None:
        face = RobotFace(pygame.Surface((800, 480), 0, 32))
        face.draw()
        face.screen = pygame.Surface((1280, 720), 0, 32)
        face.draw()
        with self.assertRaises(ValueError):
            face.set_emotion("doubt")


if __name__ == "__main__":
    unittest.main()
