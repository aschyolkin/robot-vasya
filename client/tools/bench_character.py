"""Рендер в память, по одному варианту в процессе. Не измеряет вывод HDMI."""

import argparse
import json
import os
import statistics
import sys
import time
from pathlib import Path

os.environ["SDL_VIDEODRIVER"] = "dummy"
os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pygame as pg
from face.adapter import FaceAdapter
from face.motion import SHAPES
from face.runner import FaceRunner, read_rss_mb
from statusbar import StatusModel


def measure(mode: str, height: int, brightness: int, count: int) -> dict:
    pg.display.init()
    pg.font.init()
    pg.display.set_mode((1, 1))
    target = pg.Surface((height * 16 // 9, height))
    now = 0.0
    face = FaceAdapter(clock=lambda: now, visemes_enabled=True)
    face.set_brightness(brightness)
    face.set_caption("Давай ещё тостер к интернету подключим, чего мелочиться.")
    runner = FaceRunner(face, character=mode != "classic", effects=mode == "e", status=StatusModel())
    times = []
    shapes = tuple(SHAPES)
    for i in range(count + 1):
        now = i / 30
        if i % 150 == 0:
            face.set_state("LISTENING")
        elif i % 150 == 30:
            face.set_state("THINKING")
        elif i % 150 == 60:
            face.set_emotion("sarcastic")
            face.set_state("SPEAKING")
        if i % 150 >= 60:
            face.set_articulation(0.8, shapes[(i // 2) % len(shapes)])
        start = time.perf_counter()
        runner.draw_frame(target, face.snapshot(), now, 1 / 30)
        times.append(1000 * (time.perf_counter() - start))
        if i == 0:
            cpu = time.process_time()
    per_frame = (time.process_time() - cpu) * 1000 / count
    first = times.pop(0)
    p95 = statistics.quantiles(times, n=20)[-1]
    return {
        "mode": mode,
        "height": height,
        "brightness": brightness,
        "frames": count,
        "first_ms": round(first, 2),
        "p50_ms": round(statistics.median(times), 2),
        "p95_ms": round(p95, 2),
        "cpu_ms": round(per_frame, 2),
        "rss_mib": round(read_rss_mb() or 0, 1),
        "late": sum(ms > 1000 / 30 for ms in times),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("classic", "e", "static"))
    parser.add_argument("--height", type=int, default=720, choices=(720, 1080))
    parser.add_argument("--brightness", type=int, default=100, choices=range(101), metavar="0..100")
    parser.add_argument("--cycles", type=int, default=3)
    args = parser.parse_args()
    print(json.dumps(measure(args.mode, args.height, args.brightness, max(1, args.cycles) * 150)))
