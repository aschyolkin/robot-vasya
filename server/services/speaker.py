"""Привязка диалога к голосу (ТЗ server/04): после «Вася» отвечаем только тому, кто позвал.

Голосовой отпечаток (эмбеддинг диктора, sherpa-onnx + 3D-Speaker) считается из фразы, на которую
откликнулся Вася, и живёт только в памяти сессии, пока открыто окно диалога: не пишется ни на диск,
ни в БД, ни в лог. Закрылось окно или сессия — отпечаток выброшен.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

SAMPLE_RATE = 16000
MIN_EMBED_S = 0.5         # короче — эмбеддинг ненадёжен (одно «да», «Вася»)
MIN_VERIFY_S = 1.2        # столько речи хозяина накоплено — только тогда фразы сверяем с ним
SHORT_PHRASE_S = 1.5      # короткие фразы сверяем мягче
SHORT_PENALTY = 0.1
MAX_WEIGHT_S = 4.0        # вклад одной фразы в отпечаток ограничен


class Embedder(Protocol):
    def embed(self, pcm: bytes) -> tuple[list[float], float] | None:
        """PCM int16 16 кГц -> (единичный вектор, длительность в секундах) или None, если слишком коротко."""


class SherpaSpeakerEmbedder:
    """Один экземпляр на процесс (модель ~40 МБ), вызовы под замком; ~0,1 с на фразу."""

    def __init__(self, model: Path, threads: int = 1) -> None:
        import numpy as np
        import sherpa_onnx
        self._np = np
        cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(model), num_threads=threads)
        self._ex = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)
        self._lock = threading.Lock()

    def embed(self, pcm: bytes) -> tuple[list[float], float] | None:
        np = self._np
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        secs = len(samples) / SAMPLE_RATE
        if secs < MIN_EMBED_S:
            return None
        with self._lock:
            stream = self._ex.create_stream()
            stream.accept_waveform(SAMPLE_RATE, samples)
            stream.input_finished()
            vec = np.asarray(self._ex.compute(stream), dtype=np.float32)
        norm = float(np.linalg.norm(vec))
        if norm == 0.0:
            return None
        return (vec / norm).tolist(), secs


def build_speaker_embedder(model: str) -> SherpaSpeakerEmbedder | None:
    if not model:
        return None
    path = Path(model)
    if not path.is_file():
        raise SystemExit("VASYA_SPEAKER_MODEL: файл модели не найден")
    try:
        import sherpa_onnx  # noqa: F401
    except ImportError:
        raise SystemExit("VASYA_SPEAKER_MODEL задан, но пакет sherpa-onnx не установлен") from None
    emb = SherpaSpeakerEmbedder(path)
    emb.embed(bytes(SAMPLE_RATE * 2))          # проверка загрузки при старте
    return emb


def _dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


@dataclass
class VoiceLock:
    """Чей голос сейчас слушаем. Хранит усреднённый отпечаток хозяина в памяти."""

    threshold: float
    _vec: list[float] | None = None
    _secs: float = 0.0

    @property
    def verifiable(self) -> bool:
        return self._vec is not None and self._secs >= MIN_VERIFY_S

    def similarity(self, vec: list[float]) -> float:
        return _dot(self._vec, vec) if self._vec is not None else 1.0

    def matches_interrupt(self, vec: list[float]) -> bool:
        """Для перебивания нужен образец позвавшего и полный порог сходства."""
        return self._vec is not None and self.similarity(vec) >= self.threshold

    def matches(self, vec: list[float], secs: float) -> bool:
        """Тот же ли голос. Пока хозяин не набрал достаточно речи — принимаем всех (сверять не с чем)."""
        if not self.verifiable:
            return True
        need = self.threshold - (SHORT_PENALTY if secs < SHORT_PHRASE_S else 0.0)
        return self.similarity(vec) >= need

    def adopt(self, vec: list[float], secs: float) -> None:
        """Новый хозяин (обращение «Вася» — всегда начинает диалог заново)."""
        self._vec, self._secs = list(vec), min(secs, MAX_WEIGHT_S)

    def refine(self, vec: list[float], secs: float) -> None:
        """Принятая фраза хозяина уточняет отпечаток (среднее с весом по длительности)."""
        if self._vec is None:
            self.adopt(vec, secs)
            return
        w_new = min(secs, MAX_WEIGHT_S)
        mixed = [a * self._secs + b * w_new for a, b in zip(self._vec, vec)]
        norm = sum(x * x for x in mixed) ** 0.5 or 1.0
        self._vec = [x / norm for x in mixed]
        self._secs = min(self._secs + w_new, 3 * MAX_WEIGHT_S)

    def clear(self) -> None:
        self._vec, self._secs = None, 0.0
