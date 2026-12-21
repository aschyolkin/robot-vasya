"""Локальные ответы по одному кадру. Векторы лиц остаются в галерее NAS."""

from pathlib import Path

import cv2

from . import objects
from .detector import Detector
from .gestures import GestureDetector
from .identity import FaceGallery


class Analysis:
    def __init__(self, models: Path, detector: Detector, gallery: Path) -> None:
        self.detector = detector
        self.gallery = FaceGallery(models / "sface.onnx", gallery)
        self.gestures = GestureDetector(models)

    def __call__(self, action: str, name: str, jpeg: bytes | None) -> dict | bytes:
        if action in ("enroll", "forget"):
            if not name or not name.replace("-", "").replace(" ", "").isalpha():
                return {"status": "invalid_name"}
            name = name.title()
        if action == "forget":
            return {"status": "forgotten" if self.gallery.forget(name) else "missing"}
        frame = self.detector.decode(jpeg)
        if action == "describe":
            # UVC MJPEG от C310 пропускает DHT. Для отдельного снимка нужны
            # собственные таблицы, даже если декодер камеры их подставляет сам.
            for quality in (88, 70):
                ok, data = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, quality])
                if ok and data.nbytes <= 256 * 1024:
                    return data.tobytes()
            return {"status": "offline"}
        if action == "objects":
            labels = dict.fromkeys(objects.RUSSIAN[o["label"]]
                                   for o in objects.detect(frame, self.detector.people))
            return {"status": "objects", "labels": list(labels)[:8]}
        if action == "gesture":
            return {"status": "gesture", "pose": self.gestures(frame)}
        _, faces = self.detector.faces.detect(frame)
        if faces is None or not len(faces):
            return {"status": "no_face"}
        if len(faces) != 1:
            return {"status": "many_faces"}
        if min(faces[0][2:4]) < 64:
            return {"status": "small_face"}
        vector = self.gallery.feature(frame, faces[0])
        if action == "enroll":
            if self.gallery.contains(name):
                return {"status": "exists"}
            self.gallery.enroll(name, vector)
            return {"status": "enrolled"}
        return {"status": "identity", "name": self.gallery.identify(vector)}
