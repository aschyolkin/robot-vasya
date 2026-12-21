"""Выбираем лицо, а если его не видно - верхнюю часть силуэта человека."""

from pathlib import Path

import cv2
import numpy as np


def _target(kind: str, x: float, y: float) -> dict:
    return {"kind": kind, "point": [round(min(1., max(0., float(v))), 4) for v in (x, y)]}


class Detector:
    def __init__(self, models: Path) -> None:
        cv2.setNumThreads(1)
        self.faces = cv2.FaceDetectorYN.create(str(models / "yunet.onnx"), "", (640, 480), 0.82)
        self.people = cv2.dnn.readNet(str(models / "nanodet.onnx"))

    @staticmethod
    def decode(jpeg: bytes) -> np.ndarray:
        if not jpeg.startswith(b"\xff\xd8") or not jpeg.endswith(b"\xff\xd9"):
            raise ValueError("JPEG")
        try:
            frame = cv2.imdecode(np.frombuffer(jpeg, np.uint8),
                                 cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
        except cv2.error as exc:
            raise ValueError("JPEG") from exc
        if frame is None or frame.shape != (480, 640, 3):
            raise ValueError("640x480")
        return frame

    def __call__(self, jpeg: bytes) -> dict:
        frame = self.decode(jpeg)
        _, faces = self.faces.detect(frame)
        if faces is not None and len(faces):
            x, y, w, h = max(faces, key=lambda f: f[2] * f[3])[:4]
            return _target("face", (x + w / 2) / 640, (y + h / 2) / 480)
        return self._person(frame)

    def _person(self, frame: np.ndarray) -> dict:
        # NanoDet-Plus 416, как в OpenCV Zoo. Поля сверху и снизу по 52 пикселя.
        rgb = cv2.resize(frame, (416, 312))[:, :, ::-1]
        image = np.zeros((416, 416, 3), dtype=np.float32)
        image[52:364] = rgb
        image -= (103.53, 116.28, 123.675)
        image /= (57.375, 57.12, 58.395)
        self.people.setInput(cv2.dnn.blobFromImage(image))
        outputs = self.people.forward(self.people.getUnconnectedOutLayersNames())
        # COCO, класс 0. Достаточно одной наиболее уверенной рамки.
        best = 0.50
        result = {"kind": "none", "point": None}
        for stride, scores, boxes in zip((8, 16, 32), outputs[::2], outputs[1::2]):
            i = int(scores[0, :, 0].argmax())
            confidence = scores[0, i, 0]
            if confidence < best or scores[0, i].argmax() != 0:
                continue
            best = confidence
            logits = boxes[0, i].reshape(4, 8)
            weights = np.exp(logits - logits.max(axis=1, keepdims=True))
            left, top, right, bottom = weights @ np.arange(8) / weights.sum(axis=1) * stride
            row, col = divmod(i, 416 // stride)
            cx = col * stride + (stride - 1) / 2
            cy = row * stride + (stride - 1) / 2 - 52
            y1, y2 = max(0, cy - top), min(312, cy + bottom)
            result = _target("person", (cx + (right - left) / 2) / 416, (0.8 * y1 + 0.2 * y2) / 312)
        return result
