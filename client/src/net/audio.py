"""Opus, огибающая и оценка артикуляции в темпе вывода PCM."""

from __future__ import annotations

import asyncio
import logging
import math
import sys
from array import array
from collections import deque
from dataclasses import dataclass
from typing import Callable, Iterator

import core.states  # noqa: F401  (путь к пакету protocol)
from protocol.audio import UPLINK_SAMPLE_RATE, samples_per_frame
from protocol.opus import OpusDecoder, OpusEncoder

from .audio_io import AudioPlayback

log = logging.getLogger(__name__)

SILENCE_DB = -50.0   # ниже — рот закрыт
LOUD_DB = -10.0      # выше — рот открыт полностью
MAX_QUEUED_FRAMES = 50  # ~3 с при 60 мс; больше — сервер шлёт быстрее реального темпа, старое выкидываем


def _samples(pcm: bytes) -> array:
    samples = array("h")
    samples.frombytes(pcm[: len(pcm) // 2 * 2])
    if sys.byteorder == "big":
        samples.byteswap()
    return samples


def _level(energy: int, count: int) -> float:
    if not count:
        return 0.0
    rms = math.sqrt(energy / count)
    if rms < 1.0:
        return 0.0
    db = 20.0 * math.log10(rms / 32768.0)
    return max(0.0, min(1.0, (db - SILENCE_DB) / (LOUD_DB - SILENCE_DB)))


def pcm_level(pcm: bytes) -> float:
    """PCM int16 LE mono -> громкость 0..1 (RMS в дБFS)."""
    samples = _samples(pcm)
    return _level(math.sumprod(samples, samples), len(samples))


def pcm_articulation(pcm: bytes, sample_rate: int = 24000) -> tuple[float, str | None]:
    """Оценка формы по спектру одного PCM16 LE кадра, без распознавания фонем.

    По корреляции соседних отсчётов оцениваем частоту тона с такой же
    долей энергии высоких частот. Для коротких обрывков оставляем RMS.
    """
    samples = _samples(pcm)
    energy = math.sumprod(samples, samples)
    level = _level(energy, len(samples))
    if sample_rate <= 0 or len(samples) < max(2, sample_rate // 200):
        return level, None
    if level == 0.0:
        return level, "closed"
    norm = energy - (samples[0] ** 2 + samples[-1] ** 2) / 2
    corr = math.sumprod(samples[:-1], samples[1:]) / norm
    hz = sample_rate * math.acos(max(-1.0, min(1.0, corr))) / math.tau
    for cutoff, shape in ((300, "narrow"), (500, "round"), (800, "oval"),
                          (1150, "open"), (1750, "wide"), (2550, "smile"),
                          (3800, "teeth")):
        if hz < cutoff:
            return level, shape
    return level, "hiss"


def apply_gain(pcm: bytes, gain: float) -> bytes:
    """Программное усиление микрофона (PCM int16 LE) с ограничением на ±32767 — без переполнения и щелчков."""
    if gain == 1.0 or not pcm:
        return pcm
    samples = array("h")
    samples.frombytes(pcm[: len(pcm) // 2 * 2])
    if sys.byteorder == "big":
        samples.byteswap()
    out = array("h", (max(-32768, min(32767, int(s * gain))) for s in samples))
    if sys.byteorder == "big":
        out.byteswap()
    return out.tobytes()


@dataclass
class _Sentence:
    direction: dict | None
    started: bool = False


@dataclass
class _Frame:
    level: float
    viseme: str | None
    sentence: _Sentence | None
    due: float = 0.0
    number: int = 0


class DownlinkMeter:
    """Отсчитывает время от записи в плеер. Без устройства моделирует тот же темп."""

    def __init__(self, sample_rate: int, frame_ms: int,
                 on_level: Callable[[float], None], *,
                 player: AudioPlayback | None = None,
                 buffer_s: float = 0.0,
                 on_progress: Callable[[int], None] | None = None,
                 on_articulation: Callable[[float, str | None], None] | None = None,
                 on_direction: Callable[[dict | None], None] | None = None) -> None:
        self._decoder = OpusDecoder(sample_rate)
        self._sample_rate = sample_rate
        self._player = player
        self._buffer_s = buffer_s
        self._on_progress = on_progress
        self._due = 0.0
        self._reset = asyncio.Event()
        self._draining = False
        self.skipped = 0
        self.peak_delay_ms = 0.0
        self._frame_s = frame_ms / 1000.0
        self._on_level = on_level
        self._on_articulation = on_articulation
        self._on_direction = on_direction
        self._sentence: _Sentence | None = None
        self._levels: deque[_Frame] = deque(maxlen=MAX_QUEUED_FRAMES)
        self._generation = 0
        self._wake = asyncio.Event()
        self._idle = asyncio.Event()
        self._idle.set()
        self.frames = 0
        self.bad_frames = 0

    @property
    def animated(self) -> bool:
        return self._on_articulation is not None or self._on_direction is not None

    def sentence(self, direction: dict | None) -> None:
        # Кадры одной фразы делят метку. Если первый отброшен, сработает следующий.
        self._sentence = _Sentence(direction)

    def feed(self, packet: bytes) -> bool:
        """Один Opus-пакет. False - битый (пропущен)."""
        try:
            pcm = self._decoder.decode(packet)
        except Exception:  # OpusError и ctypes-ошибки: пакет пропускаем, сессия жива
            self.bad_frames += 1
            return False
        self.frames += 1
        if self._on_articulation is not None:
            level, viseme = pcm_articulation(pcm, self._sample_rate)
        else:
            level, viseme = pcm_level(pcm), None
        frame = _Frame(level, viseme, self._sentence, number=self.frames)
        loop = asyncio.get_running_loop()
        received = loop.time()
        generation = self._generation

        def accepted() -> None:
            if generation == self._generation:
                # Абсолютные сроки от приёма плеером. Буфер учитываем один раз
                # на непрерывный отрезок, включая запуск после паузы.
                now = loop.time()
                frame.due = self._due if self._due >= now else now + self._buffer_s
                self._due = frame.due + self._frame_s
                self.peak_delay_ms = max(self.peak_delay_ms, (frame.due - received) * 1000)
                if len(self._levels) == self._levels.maxlen:
                    self.skipped += 1
                self._idle.clear()
                self._levels.append(frame)
                self._wake.set()

        if self._player is None:
            accepted()
        else:
            self._player.feed(pcm, accepted)
        return True

    async def wait_idle(self) -> None:
        if self._player is not None:
            await self._player.wait_idle()
        await self._idle.wait()

    async def finish(self) -> bool:
        """Не закрывать рот по таймеру, пока плеер доигрывает последний буфер."""
        self._draining = True
        generation = self._generation
        try:
            if self._player is not None and not await self._player.finish():
                return False
            await self.wait_idle()
            if generation != self._generation:
                return False
            self._show(_Frame(0.0, "closed", None))
            return True
        finally:
            if generation == self._generation:
                self._draining = False

    def _show(self, frame: _Frame) -> None:
        self._on_level(frame.level)
        sentence = frame.sentence
        if self._on_direction and sentence and not sentence.started:
            sentence.started = True
            try:
                self._on_direction(sentence.direction)
            except Exception:
                log.warning("Подсказка анимации пропущена")
        if self._on_articulation:
            try:
                self._on_articulation(frame.level, frame.viseme)
            except Exception:
                log.warning("Артикуляция недоступна, оставляем управление уровнем PCM")
                self._on_articulation = None

    def flush(self) -> None:
        """Сбросить очередь, включая ещё не принятые плеером кадры."""
        self._generation += 1
        self._sentence = None
        self._levels.clear()
        self._due = 0.0
        self._reset.set()
        self._draining = False
        self._wake.clear()
        self._idle.set()
        self._show(_Frame(0.0, None, None))

    async def run(self) -> None:
        """Показывать один кадр за период, пропуская устаревшие при задержке цикла."""
        loop = asyncio.get_running_loop()
        while True:
            await self._wake.wait()
            self._wake.clear()
            self._reset.clear()
            generation = self._generation
            while self._levels and generation == self._generation:
                delay = self._levels[0].due - loop.time()
                if delay > 0:
                    try:
                        await asyncio.wait_for(self._reset.wait(), delay)
                    except asyncio.TimeoutError:
                        pass
                    continue
                now = loop.time()
                while len(self._levels) > 1 and self._levels[1].due <= now:
                    self._levels.popleft()
                    self.skipped += 1
                frame = self._levels.popleft()
                if self._on_progress:
                    self._on_progress(frame.number - 1)
                if frame.due + self._frame_s > now:
                    self._show(frame)
                    try:
                        await asyncio.wait_for(self._reset.wait(), frame.due + self._frame_s - now)
                    except asyncio.TimeoutError:
                        pass
                else:
                    self.skipped += 1
            if generation == self._generation:
                if not self._draining:
                    self._show(_Frame(0.0, "closed", None))
                self._idle.set()
                self._wake.clear()

    def close(self) -> None:
        self.flush()
        self._decoder.close()


class TestUplink:
    """Синтетическая «фраза» вместо микрофона: тон 180–260 Гц со слоговой огибающей, Opus 16 кГц."""

    def __init__(self, frame_ms: int, sample_rate: int = UPLINK_SAMPLE_RATE) -> None:
        self.frame_ms = frame_ms
        self.sample_rate = sample_rate
        self._encoder = OpusEncoder(sample_rate, frame_ms)
        self._n = samples_per_frame(sample_rate, frame_ms)

    def frames(self, duration_s: float) -> Iterator[tuple[bytes, float]]:
        """(Opus-пакет, уровень 0..1) на каждый кадр фразы длиной duration_s."""
        total = max(1, round(duration_s * 1000 / self.frame_ms))
        phase = 0.0
        for i in range(total):
            t0 = i * self._n / self.sample_rate
            env = 0.5 + 0.5 * math.sin(2 * math.pi * 4.0 * t0)          # ~4 слога в секунду
            freq = 220.0 + 40.0 * math.sin(2 * math.pi * 0.7 * t0)
            pcm = array("h", bytes(self._n * 2))
            step = 2 * math.pi * freq / self.sample_rate
            for k in range(self._n):
                phase += step
                pcm[k] = int(9000 * env * math.sin(phase))
            if sys.byteorder == "big":
                pcm.byteswap()
            data = pcm.tobytes()
            yield self._encoder.encode(data), pcm_level(data)

    def close(self) -> None:
        self._encoder.close()
