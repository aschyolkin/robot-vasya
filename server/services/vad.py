"""VAD для режима «без кнопки» (ТЗ server/04): Silero VAD через sherpa-onnx, один backend.

Один детектор на сессию (модель 0,6 МБ, ~0,5 % одного ядра на поток). На вход — PCM int16 16 кГц после
Opus-декодера, на выход — законченные фразы (речь + пауза тишины) и признак «сейчас говорят».
Буфер ограничен: фраза не длиннее max_speech_s, внутри детектора — не больше buffer_s звука.
Аудио никуда не пишется.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol

SAMPLE_RATE = 16000


class VadSegment(bytes):
    """PCM для ASR с точной длиной звука до начала сегмента Silero."""

    def __new__(cls, pcm: bytes, pre_roll_bytes: int, *, start_sample: int = 0):
        segment = super().__new__(cls, pcm)
        segment.pre_roll_bytes = pre_roll_bytes
        segment.start_sample = start_sample  # Начало сегмента Silero без pre-roll, от reset().
        return segment

    def for_speaker(self) -> bytes:
        # Сохраняем длительность входа модели, исключая фон и эхо перед речью.
        return bytes(self.pre_roll_bytes) + self[self.pre_roll_bytes:]


class Vad(Protocol):
    def accept(self, pcm: bytes) -> list[bytes]:
        """Очередной кусок PCM int16 LE mono 16 кГц -> законченные фразы (обычно пусто)."""

    @property
    def speech(self) -> bool:
        """Сейчас идёт речь (фраза ещё не закончена)."""

    def reset(self) -> None:
        """Выбросить накопленное (после abort, mute)."""


@dataclass(frozen=True)
class VadConfig:
    model: Path
    threshold: float = 0.5
    silence_ms: int = 700          # столько тишины завершает фразу
    min_speech_ms: int = 250       # короче — не речь (щелчки, стук)
    max_speech_s: float = 25.0
    buffer_s: float = 30.0
    pre_roll_ms: int = 500         # VAD решает «речь» с запозданием 150–300 мс: начало фразы возвращаем из своего буфера


class SherpaVad:
    def __init__(self, cfg: VadConfig) -> None:
        import numpy as np
        import sherpa_onnx
        self._np = np
        c = sherpa_onnx.VadModelConfig()
        c.silero_vad.model = str(cfg.model)
        c.silero_vad.threshold = cfg.threshold
        c.silero_vad.min_silence_duration = cfg.silence_ms / 1000
        c.silero_vad.min_speech_duration = cfg.min_speech_ms / 1000
        c.silero_vad.max_speech_duration = cfg.max_speech_s
        c.sample_rate = SAMPLE_RATE
        c.num_threads = 1
        self._vad = sherpa_onnx.VoiceActivityDetector(c, buffer_size_in_seconds=cfg.buffer_s)
        self._pre = SAMPLE_RATE * cfg.pre_roll_ms // 1000
        self._ring = np.zeros(0, dtype="<i2")      # последние ~pre_roll + запас звука (для возврата начала фразы)
        self._ring_keep = self._pre + SAMPLE_RATE * 3
        self._active_keep = self._pre + int(SAMPLE_RATE * cfg.buffer_s)
        self._total = 0                            # сколько отсчётов принято с момента reset()

    def accept(self, pcm: bytes) -> list[bytes]:
        np = self._np
        chunk = np.frombuffer(pcm, dtype="<i2")
        self._ring = np.concatenate([self._ring, chunk])
        self._total += len(chunk)
        self._vad.accept_waveform(chunk.astype(np.float32) / 32768.0)
        out = []
        while not self._vad.empty():
            seg = self._vad.front
            samples = (np.clip(np.asarray(seg.samples, dtype=np.float32), -1.0, 1.0) * 32767.0).astype("<i2")
            # начало фразы: свои отсчёты от (start - pre_roll) — к моменту выдачи сегмента они ещё в кольце
            ring_start = self._total - len(self._ring)
            first = max(ring_start, seg.start - self._pre)
            head = self._ring[first - ring_start: max(first, seg.start) - ring_start]
            out.append(VadSegment(np.concatenate([head, samples]).tobytes(), head.nbytes,
                                  start_sample=seg.start))
            self._vad.pop()
        keep = self._active_keep if self.speech else self._ring_keep
        if len(self._ring) > keep:
            self._ring = self._ring[-keep:].copy()
        return out

    @property
    def speech(self) -> bool:
        return bool(self._vad.is_speech_detected())

    def reset(self) -> None:
        self._vad.reset()
        self._ring = self._np.zeros(0, dtype="<i2")
        self._total = 0


class AdaptiveVad:
    """Два порога одной модели. Короткий принимаем только с актуальной подсказкой."""

    def __init__(self, normal: Vad, early: Vad) -> None:
        self._normal = normal
        self._early = early
        self.endpoint_hint = False
        self._missed = False

    def accept(self, pcm: bytes) -> list[bytes]:
        normal = self._normal.accept(pcm)
        early = self._early.accept(pcm)
        if normal:
            self._early.reset()
            self.endpoint_hint = False
            self._missed = False
            return normal
        if early:
            # В том же пакете детектор уже мог заметить продолжение речи.
            if self.endpoint_hint and not self._missed and not self._early.speech:
                self.reset()
                return early
            # После паузы без подсказки быстрый VAD потерял начало общей фразы.
            self._missed = True
        return []

    @property
    def speech(self) -> bool:
        return self._normal.speech

    def reset(self) -> None:
        self._normal.reset()
        self._early.reset()
        self.endpoint_hint = False
        self._missed = False


def build_vad_factory(model: str, *, threshold: float = 0.5, silence_ms: int = 700,
                      max_speech_s: float = 25.0, adaptive_ms: int = 0) -> Callable[[], Vad] | None:
    """Фабрика детекторов (по одному на сессию) или None, если VAD не настроен/не установлен."""
    if adaptive_ms and not 200 <= adaptive_ms < silence_ms:
        raise ValueError("Expected 200 <= adaptive_ms < silence_ms")
    if not model:
        return None
    path = Path(model)
    if not path.is_file():
        raise SystemExit("VASYA_VAD_MODEL: файл модели не найден")
    try:
        import sherpa_onnx  # noqa: F401
    except ImportError:
        raise SystemExit("VASYA_VAD_MODEL задан, но пакет sherpa-onnx не установлен") from None
    cfg = VadConfig(path, threshold=threshold, silence_ms=silence_ms, max_speech_s=max_speech_s)

    def create() -> Vad:
        normal = SherpaVad(cfg)
        if not adaptive_ms:
            return normal
        early = SherpaVad(VadConfig(path, threshold=threshold, silence_ms=adaptive_ms,
                                    max_speech_s=max_speech_s))
        return AdaptiveVad(normal, early)

    create()  # Проверка загрузки модели при старте.
    return create


WAKE_WORDS = ("вася", "васю", "васе", "васи", "васей", "вась", "васька", "васёк", "васек", "василий",
              "васенька", "васян")


def find_wake_word(text: str, words: tuple[str, ...] = WAKE_WORDS) -> bool:
    """Есть ли в распознанной фразе обращение к Васе (текст ASR: строчные, без пунктуации)."""
    import re
    tokens = re.findall(r"[а-яё]+", text.lower())
    return any(t in words for t in tokens)


def only_wake_word(text: str, words: tuple[str, ...] = WAKE_WORDS) -> bool:
    """Фраза — только обращение («вася», «эй вася»), без просьбы."""
    import re
    tokens = [t for t in re.findall(r"[а-яёa-z]+", text.lower()) if t not in ("эй", "слушай", "ну", "а")]
    return bool(tokens) and all(t in words for t in tokens)
