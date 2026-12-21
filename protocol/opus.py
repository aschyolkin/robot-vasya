"""Тонкая обёртка libopus через ctypes — общая для сервера и клиента (без pip-зависимостей,
нужен системный libopus0). Не импортируется из protocol/__init__: пакет протокола работает и без libopus.

Uplink: один binary WebSocket frame = один Opus-пакет PCM int16 mono 16 кГц; downlink — 24 кГц.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import threading

OPUS_OK = 0
OPUS_APPLICATION_VOIP = 2048
MAX_FRAME_MS = 120          # самый длинный Opus-пакет
_lib: ctypes.CDLL | None = None
_lib_lock = threading.Lock()


class OpusError(Exception):
    """Ошибка libopus (битый пакет, неверные параметры)."""


def _load() -> ctypes.CDLL:
    global _lib
    with _lib_lock:
        if _lib is None:
            name = ctypes.util.find_library("opus") or "libopus.so.0"
            try:
                lib = ctypes.CDLL(name)
            except OSError as exc:
                raise OpusError(f"libopus не найдена ({name}): установите libopus0") from exc
            p, i, i32p = ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_int)
            lib.opus_decoder_create.restype = p
            lib.opus_decoder_create.argtypes = [ctypes.c_int32, i, i32p]
            lib.opus_decode.restype = i
            lib.opus_decode.argtypes = [p, ctypes.c_char_p, ctypes.c_int32,
                                        ctypes.POINTER(ctypes.c_int16), i, i]
            lib.opus_decoder_destroy.argtypes = [p]
            lib.opus_encoder_create.restype = p
            lib.opus_encoder_create.argtypes = [ctypes.c_int32, i, i, i32p]
            lib.opus_encode.restype = ctypes.c_int32
            lib.opus_encode.argtypes = [p, ctypes.POINTER(ctypes.c_int16), i, ctypes.c_char_p,
                                        ctypes.c_int32]
            lib.opus_encoder_destroy.argtypes = [p]
            lib.opus_strerror.restype = ctypes.c_char_p
            lib.opus_strerror.argtypes = [i]
            _lib = lib
        return _lib


def available() -> bool:
    try:
        _load()
        return True
    except OpusError:
        return False


def _err(lib: ctypes.CDLL, code: int) -> str:
    return lib.opus_strerror(code).decode("ascii", "replace")


class OpusDecoder:
    def __init__(self, sample_rate: int, channels: int = 1) -> None:
        self._lib = _load()
        err = ctypes.c_int()
        self._st = self._lib.opus_decoder_create(sample_rate, channels, ctypes.byref(err))
        if err.value != OPUS_OK or not self._st:
            raise OpusError(f"opus_decoder_create: {_err(self._lib, err.value)}")
        self.channels = channels
        self._max = sample_rate * MAX_FRAME_MS // 1000
        self._buf = (ctypes.c_int16 * (self._max * channels))()

    def decode(self, packet: bytes) -> bytes:
        """Opus-пакет -> PCM int16 little-endian. OpusError на битый пакет."""
        if self._st is None:
            raise OpusError("декодер закрыт")
        if not packet:
            raise OpusError("пустой пакет")
        n = self._lib.opus_decode(self._st, packet, len(packet), self._buf, self._max, 0)
        if n < 0:
            raise OpusError(_err(self._lib, n))
        return ctypes.string_at(self._buf, n * 2 * self.channels)

    def close(self) -> None:
        if self._st is not None:
            self._lib.opus_decoder_destroy(self._st)
            self._st = None

    def __del__(self) -> None:  # страховка; закрывать явно через close()
        self.close()


class OpusEncoder:
    def __init__(self, sample_rate: int, frame_ms: int, channels: int = 1) -> None:
        self._lib = _load()
        err = ctypes.c_int()
        self._st = self._lib.opus_encoder_create(sample_rate, channels, OPUS_APPLICATION_VOIP,
                                                 ctypes.byref(err))
        if err.value != OPUS_OK or not self._st:
            raise OpusError(f"opus_encoder_create: {_err(self._lib, err.value)}")
        self.channels = channels
        self.frame_samples = sample_rate * frame_ms // 1000
        self.frame_bytes = self.frame_samples * 2 * channels
        self._out = ctypes.create_string_buffer(4000)

    def encode(self, pcm: bytes) -> bytes:
        """Ровно один кадр PCM int16 (frame_bytes) -> Opus-пакет."""
        if self._st is None:
            raise OpusError("кодер закрыт")
        if len(pcm) != self.frame_bytes:
            raise OpusError(f"кадр {len(pcm)} байт, нужен {self.frame_bytes}")
        buf = (ctypes.c_int16 * (self.frame_samples * self.channels)).from_buffer_copy(pcm)
        n = self._lib.opus_encode(self._st, buf, self.frame_samples, self._out, len(self._out))
        if n < 0:
            raise OpusError(_err(self._lib, n))
        return self._out.raw[:n]

    def close(self) -> None:
        if self._st is not None:
            self._lib.opus_encoder_destroy(self._st)
            self._st = None

    def __del__(self) -> None:
        self.close()
