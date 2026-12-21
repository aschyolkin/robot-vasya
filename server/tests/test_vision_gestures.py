import os
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np

from server.vision_service.gestures import GestureDetector

try:
    import cv2
except ModuleNotFoundError:
    cv2 = None


@unittest.skipUnless(os.environ.get("VASYA_TEST_VISION_MODELS"), "нужны модели OpenCV Zoo")
class GestureModelTests(unittest.TestCase):
    def test_blank_frame_has_no_reliable_pose(self) -> None:
        detector = GestureDetector(Path(os.environ["VASYA_TEST_VISION_MODELS"]))
        self.assertEqual(detector(np.zeros((480, 640, 3), dtype=np.uint8)), "unknown")


class GestureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.frame = np.full((480, 640, 3), (0, 128, 255), dtype=np.uint8)
        self.points = np.zeros((39, 5), dtype=np.float32)
        self.points[11:13] = [[148, 110, 0, 3, 3], [108, 110, 0, 3, 3]]
        self.points[15:17] = [[158, 150, 0, 3, 3], [98, 150, 0, 3, 3]]
        self.confidence = np.array([[0.99]], dtype=np.float32)
        if cv2 is None:
            fake = MagicMock()
            fake.resize.side_effect = lambda frame, size, interpolation: frame[:size[1], :size[0]]
            self.enterContext(patch.dict("sys.modules", cv2=fake))
        with patch("cv2.dnn.readNet") as read:
            self.detector = GestureDetector(Path("/models"))
            read.assert_called_once_with("/models/pose.onnx")
            self.net = read.return_value
        self.net.forward.return_value = (self.points.reshape(1, -1), self.confidence)

    @unittest.skipIf(cv2 is None, "OpenCV установлен только в сервисе зрения")
    def test_model_input_keeps_aspect_ratio_and_converts_bgr_to_rgb(self) -> None:
        self.detector(self.frame)
        blob = self.net.setInput.call_args.args[0]
        self.assertEqual(blob.shape, (1, 256, 256, 3))
        self.assertEqual(blob.dtype, np.float32)
        self.assertFalse(blob[:, :32].any())
        self.assertFalse(blob[:, 224:].any())
        np.testing.assert_allclose(blob[0, 32, 0], [1, 128 / 255, 0])

    def test_wrists_above_shoulders(self) -> None:
        for left, right, expected in (
            (150, 150, "none"),
            (108, 111, "none"),
            (70, 150, "one_hand"),
            (150, 70, "one_hand"),
            (70, 70, "both_hands"),
        ):
            with self.subTest(left=left, right=right):
                self.points[15:17, 1] = [left, right]
                self.assertEqual(self.detector(self.frame), expected)

    def test_uncertain_pose_is_not_a_negative_answer(self) -> None:
        for confidence in (0.1, np.nan):
            with self.subTest(confidence=confidence):
                self.confidence[0, 0] = confidence
                self.assertEqual(self.detector(self.frame), "unknown")

    def test_detects_a_raised_hand_without_guessing_the_count(self) -> None:
        for raised, hidden in ((15, 16), (16, 15)):
            with self.subTest(raised=raised):
                self.points[raised, 1] = 70
                self.points[hidden, 4] = -1
                self.assertEqual(self.detector(self.frame), "raised")
                self.points[raised, 1] = 150
                self.assertEqual(self.detector(self.frame), "unknown")
                self.points[hidden, 4] = 3

    def test_almost_horizontal_arms_are_not_raised(self) -> None:
        self.points[15:17, :2] = [[225, 98], [35, 97]]
        self.assertEqual(self.detector(self.frame), "none")
        self.net.forward.assert_called_once()

    def test_close_view_uses_smaller_scale_only_for_clear_positive(self) -> None:
        # Крупный план из публичного dance_input.gif. На первом масштабе
        # уверенность низкая, на втором одно запястье вне кадра.
        self.points[11:13] = [[155, 113, 0, 4, 2], [115, 103, 0, 5, 4]]
        self.points[15:17] = [[144, 118, 0, 0.2, -1], [103, 64, 0, 2, 2]]
        for x, y, confidence, expected in (
            (103, 64, 0.95, "raised"), (103, 64, 0.80, "unknown"),
            (40, 64, 0.95, "unknown"), (103, 10, 0.95, "unknown"),
            (103, 120, 0.95, "unknown"),
        ):
            with self.subTest(x=x, y=y, confidence=confidence):
                self.points[16, :2] = [x, y]
                self.net.forward.side_effect = [
                    (self.points.reshape(1, -1), np.array([[0.01]])),
                    (self.points.reshape(1, -1), np.array([[confidence]])),
                ]
                self.assertEqual(self.detector(self.frame), expected)

    def test_hidden_shoulder_or_unreliable_raised_wrist_stays_unknown(self) -> None:
        self.points[15, 1] = 70
        for point, column, value in (
            (11, 3, -1), (15, 4, -1), (15, 1, 10), (15, 1, 225),
            (12, 0, -1), (15, 0, 256), (15, 1, np.nan),
        ):
            with self.subTest(point=point, column=column, value=value):
                old = self.points[point, column]
                self.points[point, column] = value
                self.assertEqual(self.detector(self.frame), "unknown")
                self.points[point, column] = old
