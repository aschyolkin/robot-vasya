"""Необязательный ускоритель для 32-битного слоя головы Васи E."""

import ctypes as ct
import logging
import math
import os
import platform
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Callable, NamedTuple

import pygame as pg

log = logging.getLogger(__name__)


class Engine(NamedTuple):
    transform: Callable
    threads: int
    executor: ThreadPoolExecutor


def load_transform() -> Engine | None:
    threads = os.getenv("VASYA_FACE_THREADS", "2")
    path = Path(__file__).with_name(f"_transform-{platform.machine()}.so")
    if threads not in ("1", "2", "3", "4") or not path.is_file():
        return None
    if pg.transform.get_smoothscale_backend() != "GENERIC":
        return None
    os.environ.setdefault("OMP_WAIT_POLICY", "PASSIVE")
    try:
        transform = ct.CDLL(str(path)).face_transform_v1
    except (AttributeError, OSError) as exc:
        log.warning("Не удалось загрузить %s, используем Pygame (%s)", path, exc)
        return None
    transform.argtypes = [ct.c_void_p, *([ct.c_int] * 7), ct.c_void_p, *([ct.c_int] * 3)]
    transform.restype = ct.c_int
    log.info("Поворот и масштабирование лица E, потоков OpenMP до %s", threads)
    return Engine(transform, int(threads), ThreadPoolExecutor(max_workers=1, thread_name_prefix="face"))


def _invoke(transform: Callable, args: list) -> int:
    # Executor может удерживать аргументы даже после Future.result().
    # Освобождаем блокировки Surface до публикации результата для blit.
    try:
        return transform(*args)
    finally:
        args.clear()


def start_transform(engine: Engine, src: pg.Surface, tilt: float, scale: float,
                   layout: float, divisor: int) -> tuple[pg.Surface, Future] | None:
    w, h = src.get_size()
    if min(w, h) < 2 or w % 2 or h % 2 or src.get_bytesize() != 4:
        return None
    # Pygame получает угол как float32. Сохраняем порядок округления размеров.
    angle = math.radians(ct.c_float(tilt).value) if abs(tilt) > 0.01 else 0.0
    c, s = math.cos(angle), math.sin(angle)
    rw = 2 * math.ceil((abs(c) * w + abs(s) * h) / 2)
    rh = 2 * math.ceil((abs(s) * w + abs(c) * h) / 2)
    width, height = (round(i * scale * layout / divisor) for i in (rw, rh))
    if width < rw or height < rh or max(width, height) > 2048:
        return None
    dst = pg.Surface((width, height), pg.SRCALPHA, 32)
    if dst.get_pitch() != width * 4 or dst.get_masks() != src.get_masks():
        return None
    transform, threads, executor = engine
    # from_buffer удерживает блокировки обоих Surface до выхода из C.
    source = ct.c_uint32.from_buffer(src.get_buffer())
    target = ct.c_uint32.from_buffer(dst.get_buffer())
    args = [
        ct.byref(source), src.get_pitch(), w, h, int(c * 65536), int(s * 65536),
        rw, rh, ct.byref(target), width, height, threads,
    ]
    return dst, executor.submit(_invoke, transform, args)
