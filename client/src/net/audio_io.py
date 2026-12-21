"""Микрофон и динамик клиента (ТЗ client/02): внешние процессы ALSA/PipeWire, сырой PCM через pipe.

Без новых зависимостей: `arecord`/`aplay` (alsa-utils, приставка) или `pw-record`/`pw-play`
(PipeWire, ноутбук для отладки). Устройство задаётся строкой:

    alsa[:УСТРОЙСТВО]      arecord/aplay -D УСТРОЙСТВО (по умолчанию default; номер карты не хардкодим)
    pipewire[:ЦЕЛЬ]        pw-record/pw-play [--target ЦЕЛЬ]

* `AudioCapture` — живёт только пока идёт фраза (listen start..stop): микрофон не открыт в остальное время.
  Отдаёт ровно один PCM-кадр за вызов, ничего не накапливает и не пишет на диск.
* `AudioPlayback` — ограниченная очередь PCM -> stdin плеера; при переполнении старое выкидывается,
  `flush()` (abort/обрыв) обрывает звук сразу.
"""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
from typing import Callable

log = logging.getLogger(__name__)

SPEC_RE = re.compile(r"(alsa|pipewire)(?::([A-Za-z0-9_.:,=@-]{1,128}))?")
READ_TIMEOUT_S = 2.0        # кадр 60 мс не пришёл за 2 с — микрофон отвалился
WRITE_TIMEOUT_S = 2.0
MAX_QUEUED_FRAMES = 50      # ~3 с звука; сервер шлёт в реальном темпе с предбуфером 3 кадра


class AudioDeviceError(RuntimeError):
    """Нет программы/устройства. Текст без содержимого звука."""


def parse_spec(spec: str) -> tuple[str, str]:
    m = SPEC_RE.fullmatch(spec.strip())
    if not m:
        raise AudioDeviceError("звуковое устройство: нужно alsa[:устройство] или pipewire[:цель]")
    return m.group(1), m.group(2) or ""


def capture_command(spec: str, sample_rate: int) -> list[str]:
    """Команда, пишущая в stdout PCM S16_LE mono sample_rate."""
    backend, target = parse_spec(spec)
    if backend == "alsa":
        return ["arecord", "-q", "-D", target or "default", "-t", "raw", "-f", "S16_LE",
                "-r", str(sample_rate), "-c", "1", "--buffer-time=120000", "-"]
    cmd = ["pw-record", "--rate", str(sample_rate), "--channels", "1", "--format", "s16",
           "--latency", "60ms", "--media-role", "Communication"]
    return cmd + (["--target", target] if target else []) + ["-"]


def playback_command(spec: str, sample_rate: int) -> list[str]:
    """Команда, читающая из stdin PCM S16_LE mono sample_rate."""
    backend, target = parse_spec(spec)
    if backend == "alsa":
        return ["aplay", "-q", "-D", target or "default", "-t", "raw", "-f", "S16_LE",
                "-r", str(sample_rate), "-c", "1", "--buffer-time=200000", "-"]
    cmd = ["pw-play", "--rate", str(sample_rate), "--channels", "1", "--format", "s16",
           "--latency", "60ms"]
    return cmd + (["--target", target] if target else []) + ["-"]


def check_command(cmd: list[str]) -> None:
    if shutil.which(cmd[0]) is None:
        raise AudioDeviceError(f"не найдена программа {cmd[0]}")


async def _kill(proc: asyncio.subprocess.Process | None) -> bool:
    if proc is None or proc.returncode is not None:
        return True
    try:
        proc.kill()
    except ProcessLookupError:
        pass
    try:
        await asyncio.wait_for(proc.wait(), 2.0)
    except asyncio.TimeoutError:
        log.warning("Звуковой процесс не завершился за 2 с")
        return False
    return True


class AudioCapture:
    """Микрофон: start() -> read_frame() по кадру -> stop()."""

    def __init__(self, cmd: list[str], frame_bytes: int) -> None:
        self.cmd = cmd
        self.frame_bytes = frame_bytes
        self._proc: asyncio.subprocess.Process | None = None
        self.frames = 0

    async def start(self) -> None:
        check_command(self.cmd)
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *self.cmd, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL)
        except OSError as exc:
            raise AudioDeviceError(f"микрофон не запущен ({exc.__class__.__name__})") from None

    async def read_frame(self) -> bytes | None:
        """Один PCM-кадр; None — микрофон остановлен, отвалился или молчит дольше таймаута."""
        if self._proc is None or self._proc.stdout is None:
            return None
        try:
            data = await asyncio.wait_for(self._proc.stdout.readexactly(self.frame_bytes),
                                          READ_TIMEOUT_S)
        except (asyncio.IncompleteReadError, asyncio.TimeoutError):
            return None
        self.frames += 1
        return data

    async def stop(self) -> None:
        proc, self._proc = self._proc, None
        await _kill(proc)

    close = stop


class AudioPlayback:
    """Динамик: feed(pcm) из цикла клиента; запись в плеер — в своей задаче run()."""

    def __init__(self, cmd: list[str], max_frames: int = MAX_QUEUED_FRAMES) -> None:
        self.cmd = cmd
        self._queue: asyncio.Queue[tuple[bytes, Callable[[], None] | None]] = asyncio.Queue(max_frames)
        self._generation = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._proc: asyncio.subprocess.Process | None = None
        self.frames = 0
        self.dropped = 0
        self._failed = False
        self.errors = 0
        self.peak_queue = 0

    @property
    def queue_size(self) -> int:
        return self._queue.qsize()

    @property
    def healthy(self) -> bool:
        return not self._failed and (self._proc is None or self._proc.returncode is None)

    async def finish(self) -> bool:
        """После tts.stop послать EOF и дождаться выхода плеера. Таймаут задаёт клиент."""
        generation = self._generation
        await self.wait_idle()
        proc = self._proc
        if proc is None or generation != self._generation:
            return False
        early_exit = proc.returncode is not None
        proc.stdin.close()
        result = await proc.wait()
        if generation != self._generation:
            return False
        self._proc = None
        if early_exit or result != 0:
            self.errors += 1
            return False
        return True

    def feed(self, pcm: bytes, on_written: Callable[[], None] | None = None) -> None:
        """Никогда не блокирует: при переполнении выкидывает самый старый кадр."""
        if self._failed:
            return
        if self._queue.full():
            self._queue.get_nowait()
            self.dropped += 1
        self._idle.clear()
        self._queue.put_nowait((pcm, on_written))
        self.peak_queue = max(self.peak_queue, self._queue.qsize())

    async def wait_idle(self) -> None:
        """Дождаться передачи последнего кадра процессу плеера."""
        await self._idle.wait()

    async def _spawn(self) -> bool:
        try:
            check_command(self.cmd)
            self._proc = await asyncio.wait_for(asyncio.create_subprocess_exec(
                *self.cmd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL), WRITE_TIMEOUT_S)
            return True
        except (OSError, AudioDeviceError) as exc:
            log.error("Динамик недоступен: %s — звук выключен до переподключения", exc)
            self._failed = True
            self.errors += 1
            return False

    async def run(self) -> None:
        """Пишет очередь в плеер, пока задачу не отменят. Плеер запускается на первом кадре."""
        try:
            while True:
                pcm, on_written = await self._queue.get()
                generation = self._generation
                if self._proc is not None and self._proc.returncode is not None:
                    self.errors += 1
                    self._proc = None
                if self._proc is None:
                    if not await self._spawn():
                        await self.flush()
                        return
                    if generation != self._generation:  # отмена во время запуска
                        proc, self._proc = self._proc, None
                        await _kill(proc)
                        continue
                try:
                    self._proc.stdin.write(pcm)
                    await asyncio.wait_for(self._proc.stdin.drain(), WRITE_TIMEOUT_S)
                    if generation == self._generation:
                        self.frames += 1
                        if on_written is not None:
                            on_written()
                except (OSError, asyncio.TimeoutError):
                    if generation != self._generation:
                        continue
                    self.errors += 1
                    log.warning("Плеер перестал принимать звук — перезапуск")
                    await _kill(self._proc)
                    self._proc = None
                if self._queue.empty():
                    self._idle.set()
        finally:
            self._idle.set()
            await asyncio.shield(_kill(self._proc))
            self._proc = None

    async def flush(self) -> bool:
        """abort: недоигранное выкинуть и замолчать сразу (плеер перезапустится на следующем кадре)."""
        self._generation += 1
        self._idle.set()
        while not self._queue.empty():
            self._queue.get_nowait()
        proc, self._proc = self._proc, None
        return await _kill(proc)

    async def close(self) -> None:
        await self.flush()
