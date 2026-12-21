import importlib.util
import unittest

import numpy as np

from server.vision_service import objects


class FakeNet:
    def setInput(self, value):
        self.input = value

    def getUnconnectedOutLayersNames(self):
        return []

    def forward(self, names):
        result = []
        for stride in (8, 16, 32):
            count = (416 // stride) ** 2
            scores = np.zeros((1, count, 80), dtype=np.float32)
            boxes = np.zeros((1, count, 32), dtype=np.float32)
            if stride == 8:
                i = 26 * 52 + 26
                scores[0, i, 39] = 0.9
                boxes[0, i] = np.tile([0, 0, 8, 0, 0, 0, 0, 0], 4)
            result.extend((scores, boxes))
        return result


@unittest.skipUnless(importlib.util.find_spec("cv2"), "нужен OpenCV из образа зрения")
class ObjectTests(unittest.TestCase):
    def test_detects_bottle_and_normalizes_box(self):
        net = FakeNet()
        result = objects.detect(np.zeros((480, 640, 3), dtype=np.uint8), net)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['label'], 'bottle')
        self.assertTrue(all(0 <= x <= 1 for x in result[0]['box']))
        self.assertEqual(net.input.shape, (1, 3, 416, 416))

    def test_threshold(self):
        frame = np.zeros((480, 640, 3), dtype=np.uint8)
        self.assertEqual(objects.detect(frame, FakeNet(), threshold=0.95), [])
