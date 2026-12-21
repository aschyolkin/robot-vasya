"""Зрение на отдельном соединении. Экран берёт последний принятый сервером JPEG."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import ssl
import threading
import time
from collections import deque
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit


log = logging.getLogger("vision")
ws_log = logging.getLogger("vision.socket")
ws_log.setLevel(logging.INFO)
Point = tuple[float, float]
# Единственный писатель публикует цель и время одним присваиванием.
_latest: tuple[float, Point | None] | None = None
_preview_lock = threading.Lock()
_preview_enabled = False
_preview_frame: tuple[float, bytes] | None = None
_pending_frames: deque[tuple[float, bytes]] = deque(maxlen=2)


def set_preview(visible: bool) -> None:
    global _preview_enabled, _preview_frame
    with _preview_lock:
        if visible == _preview_enabled:
            return
        _preview_enabled = visible
        _preview_frame = None
        _pending_frames.clear()
    log.info("Окно камеры %s", "открыто" if visible else "закрыто")


def preview() -> bytes | None:
    """Сглаживаем приход двух JPEG между отрисовками, без накопления задержки."""
    global _preview_frame
    with _preview_lock:
        now = time.monotonic()
        if _pending_frames:
            _preview_frame = _pending_frames.popleft()
            if _pending_frames and now - _preview_frame[0] > 0.15:
                _preview_frame = _pending_frames.popleft()
        if _preview_frame is not None and now - _preview_frame[0] < 1.5:
            return _preview_frame[1]
        _preview_frame = None
        return None


def preview_enabled() -> bool:
    with _preview_lock:
        return _preview_enabled


def _publish(frame: bytes | None, now: float) -> None:
    global _preview_frame
    with _preview_lock:
        if _preview_enabled and frame is not None:
            _pending_frames.append((now, frame))
        else:
            _preview_frame = None
            _pending_frames.clear()


def sample() -> tuple[bool, Point | None] | None:
    value = _latest
    if value is None:
        return None
    seen, point = value
    age = time.monotonic() - seen
    return age < 2.5, point if age < 0.8 else None


def parse_target(message: str) -> Point | None:
    data = json.loads(message)
    if data == {"kind": "none", "point": None}:
        return None
    if isinstance(data, dict) and data.get("kind") in ("face", "person"):
        point = data.get("point")
        if (isinstance(point, list) and len(point) == 2
                and all(type(x) in (float, int) and 0 <= x <= 1 for x in point)):
            return point[0], point[1]
    raise ValueError("invalid target")


async def read_frames(reader: asyncio.StreamReader, frames: asyncio.Queue) -> None:
    while True:
        size = int.from_bytes(await reader.readexactly(4), "big")
        if not 4 <= size <= 256 * 1024:
            raise ValueError("invalid camera frame")
        frame = await reader.readexactly(size)
        if frames.full():
            frames.get_nowait()
        frames.put_nowait(frame)


async def track(ws, frames: asyncio.Queue, active: Callable[[], bool]) -> None:
    global _latest
    next_send = last_seen = 0.
    point = None
    count = hits = size = 0
    started = time.monotonic()
    while True:
        frame = await asyncio.wait_for(frames.get(), 5)
        now = time.monotonic()
        if now < next_send and not active():
            continue
        async with asyncio.timeout(2):
            await ws.send(frame)
            target = parse_target(await ws.recv())
        if target is not None:
            last_seen, point = now, target
            hits += 1
        elif now - last_seen > 0.45:
            point = None
        _latest = now, point
        _publish(frame, time.monotonic())
        # При активном диалоге отправляем каждый кадр. В ожидании 5 или 1 FPS.
        next_send = now + (0.16 if now - last_seen < 2 else 0.95)
        count += 1
        size += len(frame)
        if now - started >= 30:
            log.info("зрение %.1f кадр/с, %.0f КиБ/с, с целью %d/%d",
                     count / (now - started), size / 1024 / (now - started), hits, count)
            started, count, hits, size = now, 0, 0, 0


async def capture(ws, device: str, active: Callable[[], bool]) -> None:
    camera = await asyncio.create_subprocess_exec(
        str(Path(__file__).with_name("_camera")), device, stdout=asyncio.subprocess.PIPE)
    try:
        frames = asyncio.Queue(maxsize=1)
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(read_frames(camera.stdout, frames))
            tasks.create_task(track(ws, frames, active))
    finally:
        if camera.returncode is None:
            try:
                camera.terminate()
            except ProcessLookupError:
                pass
        await camera.communicate()


async def _run(config, device: str, active: Callable[[], bool]) -> None:
    from websockets.asyncio.client import connect
    global _latest
    host = urlsplit(config.url).hostname
    address = f"[{host}]" if ":" in host else host
    key = hmac.digest(config.token.encode(), b"vasya-vision-v1", "sha256").hex()
    while True:
        try:
            cert = os.environ.get("VASYA_VISION_CERT", "/etc/vasya-vision.pem")
            tls = ssl.create_default_context(cafile=cert)
            async with connect(f"wss://{address}:30767/vision/v1/", ssl=tls, proxy=None,
                               additional_headers={"Authorization": "Bearer " + key},
                               compression=None, max_size=1024, max_queue=1, open_timeout=4,
                               close_timeout=1, logger=ws_log) as ws:
                await capture(ws, device, active)
        except Exception as exc:
            _latest = (-float("inf"), None)
            _publish(None, 0)
            cause = exc.exceptions[0] if isinstance(exc, ExceptionGroup) else exc
            log.warning("Зрение недоступно (%s), повтор через 5 с", type(cause).__name__)
            await asyncio.sleep(5)


def start(config, active: Callable[[], bool], stop: threading.Event) -> threading.Thread | None:
    global _latest
    device = os.environ.get("VASYA_CAMERA")
    if not device:
        return None
    _latest = (-float("inf"), None)

    async def run() -> None:
        task = asyncio.create_task(_run(config, device, active))
        try:
            while not stop.is_set() and not task.done():
                await asyncio.sleep(0.2)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def worker() -> None:
        global _latest
        try:
            asyncio.run(run())
        finally:
            _latest = None
            set_preview(False)

    thread = threading.Thread(target=worker, daemon=True, name="vision")
    thread.start()
    return thread
