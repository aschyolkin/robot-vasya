"""Поднятые руки одного человека по ключевым точкам MediaPipe Pose."""

from pathlib import Path

import numpy as np


class GestureDetector:
    def __init__(self, models: Path) -> None:
        import cv2

        self.net = cv2.dnn.readNet(str(models / "pose.onnx"))

    def __call__(self, frame: np.ndarray) -> str:
        """Принять кадр BGR 640x480. При неполной позе число рук неизвестно."""
        result = self._detect(frame, width=256, top=32, threshold=0.7)
        if result != "unknown":
            return result
        # На крупном плане даём модели место для туловища ниже кадра.
        # Во втором масштабе подтверждаем только сам факт поднятой руки.
        close = self._detect(frame, width=160, top=16, threshold=0.9)
        return "raised" if close in ("raised", "one_hand", "both_hands") else "unknown"

    def _detect(self, frame: np.ndarray, *, width: int, top: int, threshold: float) -> str:
        import cv2

        # MediaPipe принимает квадрат RGB в формате NHWC со значениями 0..1.
        height = width * 3 // 4
        left = (256 - width) // 2
        image = cv2.resize(frame, (width, height), interpolation=cv2.INTER_AREA)
        blob = np.zeros((1, 256, 256, 3), dtype=np.float32)
        blob[0, top:top + height, left:left + width] = image[:, :, ::-1]
        blob /= 255
        self.net.setInput(blob)
        landmarks, confidence = self.net.forward(("Identity", "Identity_1"))
        if not threshold <= confidence.item() <= 1:
            return "unknown"

        # Плечи и запястья. Последние два поля - логиты видимости и
        # присутствия точки в кадре. Исключаем также поля вокруг изображения.
        points = landmarks.reshape(-1, 5)[[11, 12, 15, 16]]
        visible = (np.isfinite(points).all(axis=1) & (points[:, 3:] >= 0.5).all(axis=1)
                   & (points[:, 0] >= left) & (points[:, 0] < left + width)
                   & (points[:, 1] >= top) & (points[:, 1] < top + height))
        if not visible[:2].all():
            return "unknown"
        # Разведённые в стороны руки могут быть чуть выше плеч.
        margin = max(8, abs(points[0, 0] - points[1, 0]) * 0.25)
        dx = abs(points[:2, 0] - points[2:, 0])
        raised = visible[2:] & (points[:2, 1] - points[2:, 1] > np.maximum(margin, dx * 0.25))
        if not visible[2:].all():
            return "raised" if raised.any() else "unknown"
        return ("none", "one_hand", "both_hands")[np.count_nonzero(raised)]
