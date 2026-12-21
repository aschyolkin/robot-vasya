"""Локальные CPU-движки для моно PCM16 LE, 16 кГц."""

from __future__ import annotations

import ctypes
import os
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np


def _samples(pcm: bytes) -> np.ndarray:
    import numpy as np

    audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
    audio /= 32768
    return audio


class GigaAM4Engine:
    def __init__(self, directory: Path, threads: int) -> None:
        import onnx_asr
        import onnxruntime

        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        self.model = onnx_asr.load_model(
            "gigaam-v4-e2e-rnnt",
            directory,
            quantization="int8",
            sess_options=options,
            providers=["CPUExecutionProvider"],
        )

    def transcribe(self, pcm: bytes) -> str:
        return self.model.recognize(_samples(pcm), sample_rate=16000).strip()


def _load_ore(path: Path) -> ctypes.CDLL:
    ore = ctypes.CDLL(str(path.resolve()))
    pointer = ctypes.c_void_p
    string = ctypes.c_char_p
    signatures = {
        "ore_model_open": ([string, ctypes.POINTER(string)], pointer),
        "ore_model_close": ([pointer], None),
        "ore_session_open": ([pointer, ctypes.c_int], pointer),
        "ore_session_close": ([pointer], None),
        "ore_run": ([pointer, ctypes.POINTER(ctypes.c_float), ctypes.c_int], ctypes.c_int),
        "ore_text": ([pointer], string),
    }
    for name, (arguments, result) in signatures.items():
        function = getattr(ore, name)
        function.argtypes = arguments
        function.restype = result
    return ore


class OpenRambleEngine:
    def __init__(self, directory: Path, threads: int) -> None:
        self._ore = _load_ore(directory / "libore.so")
        self._lock = Lock()
        error = ctypes.c_char_p()
        path = directory / "openramble-voice-v5-Q8_0.gguf"
        self._model = self._ore.ore_model_open(os.fsencode(path), ctypes.byref(error))
        if not self._model:
            raise RuntimeError(f"Не удалось открыть {path}: {error.value!r}")
        self._session = self._ore.ore_session_open(self._model, threads)
        if not self._session:
            self._ore.ore_model_close(self._model)
            raise RuntimeError("Не удалось создать сессию OpenRamble")

    def transcribe(self, pcm: bytes) -> str:
        audio = _samples(pcm)
        samples = audio.ctypes.data_as(ctypes.POINTER(ctypes.c_float))
        # При отмене HTTP-запроса рабочий поток может всё ещё использовать сессию.
        with self._lock:
            if not self._session:
                raise RuntimeError("Сессия OpenRamble закрыта")
            status = self._ore.ore_run(self._session, samples, len(audio))
            if status:
                raise RuntimeError(f"Ошибка OpenRamble, код {status}")
            return self._ore.ore_text(self._session).decode("utf-8").strip()

    def close(self) -> None:
        with self._lock:
            if self._session:
                self._ore.ore_session_close(self._session)
                self._session = None
                self._ore.ore_model_close(self._model)


def load_alternative(
    provider: str, directory: Path, threads: int
) -> GigaAM4Engine | OpenRambleEngine:
    if provider == "gigaam4":
        return GigaAM4Engine(directory, threads)
    if provider == "openramble":
        return OpenRambleEngine(directory, threads)
    raise ValueError(f"Неизвестный движок ASR: {provider}")
