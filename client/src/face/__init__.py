"""Лицо робота (face.robot) и его связь с голосовым контроллером."""

from .adapter import FaceAdapter, FaceSnapshot, resolve_face_emotion

__all__ = ["FaceAdapter", "FaceSnapshot", "resolve_face_emotion"]
