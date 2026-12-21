"""Регистрация и сравнение лиц по локальным векторным представлениям."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import numpy as np


class FaceGallery:
    def __init__(self, model: Path, path: Path, threshold: float = 0.45, margin: float = 0.06):
        import cv2
        self.recognizer = cv2.FaceRecognizerSF.create(str(model), "")
        self.path = path
        self.threshold = threshold
        self.margin = margin

    def feature(self, frame, face):
        aligned = self.recognizer.alignCrop(frame, face)
        vector = np.asarray(self.recognizer.feature(aligned), dtype=np.float32).reshape(-1)
        norm = np.linalg.norm(vector)
        if not np.isfinite(norm) or norm < 1e-8:
            raise ValueError("invalid face")
        return vector / norm

    def _load(self):
        if not self.path.exists():
            return {}
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        return {name.strip().title(): np.asarray(vector, dtype=np.float32)
                for name, vector in raw.items()}

    def contains(self, name: str) -> bool:
        return name.strip().title() in self._load()

    def enroll(self, name: str, vector) -> None:
        name = name.strip().title()
        if not name or len(name) > 60 or any(ord(c) < 32 for c in name):
            raise ValueError("invalid name")
        vector = np.asarray(vector, dtype=np.float32).reshape(-1)
        norm = np.linalg.norm(vector)
        if len(vector) != 128 or not np.isfinite(norm) or norm < 1e-8:
            raise ValueError("invalid embedding")
        values = {key: item.tolist() for key, item in self._load().items()}
        values[name] = (vector / norm).tolist()
        self._save(values)

    def _save(self, values: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, temp = tempfile.mkstemp(dir=self.path.parent, prefix=".gallery-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(values, stream, ensure_ascii=False)
            os.replace(temp, self.path)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)

    def identify(self, vector):
        vector = np.asarray(vector, dtype=np.float32).reshape(-1)
        norm = np.linalg.norm(vector)
        if len(vector) != 128 or not np.isfinite(norm) or norm < 1e-8:
            raise ValueError("invalid embedding")
        vector = vector / norm
        scores = sorted(((float(np.dot(vector, saved)), name) for name, saved in self._load().items()
                         if saved.shape == vector.shape and np.all(np.isfinite(saved))), reverse=True)
        if not scores or scores[0][0] < self.threshold:
            return None
        if len(scores) > 1 and scores[0][0] - scores[1][0] < self.margin:
            return None
        return scores[0][1]

    def forget(self, name: str) -> bool:
        name = name.strip().title()
        values = self._load()
        if name not in values:
            return False
        del values[name]
        self._save({key: item.tolist() for key, item in values.items()})
        return True
