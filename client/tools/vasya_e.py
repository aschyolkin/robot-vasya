"""Автономная проба мимики Васи E. Пробел - пауза, стрелки - шаг, Esc - выход."""

import argparse
import math
import os
import sys
from itertools import pairwise
from pathlib import Path

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import pygame as pg
from face.character import Actor, V
from face.motion import Expression, Pose, hold, ramp

FPS, SECONDS = 30, 12
SIZE = (1280, 720)
sin, pi = math.sin, math.pi


def mix(a: float, b: float, u: float) -> float:
    return a + (b - a) * u


def curve(t: float, *keys: tuple[float, float]) -> float:
    for (a, x), (b, y) in pairwise(keys):
        if t < b:
            return mix(x, y, ramp(t, a, b))
    return keys[-1][1]


def demo_pose(t: float) -> Pose:
    phase = 2 * pi * t / SECONDS
    listen = hold(t, 0.75, 1.24, 2.19, 2.8)
    think = hold(t, 2.36, 2.98, 4.0, 4.68)
    snark = hold(t, 4.4, 5.05, 6.34, 6.8)
    laugh = hold(t, 6.49, 6.92, 7.98, 8.48)
    grin = hold(t, 4.52, 5.09, 8.20, 8.80)
    anger = hold(t, 8.55, 8.92, 10.34, 10.91)
    beat = sin(2 * pi * (t - 6.8) * 3.05)
    opening = laugh * (0.72 + 0.27 * beat) + 0.22 * snark * hold(t, 5.25, 5.4, 6.0, 6.25) * (
        0.5 + 0.5 * sin(22 * t)
    )
    blink = max(
        [hold(t, b - 0.065, b, b + 0.025, b + 0.13) for b in (0.52, 2.42, 4.33, 6.47, 8.46, 10.54, 11.49)]
        + [laugh]
    )
    gaze = V(
        curve(
            t,
            (0, 4),
            (0.65, 4),
            (0.79, -19),
            (1.66, -19),
            (1.8, -8),
            (2.54, -8),
            (2.74, 16),
            (3.42, 16),
            (3.54, 5),
            (4.13, 5),
            (4.32, -5),
            (4.88, 3),
            (5.7, 3),
            (5.85, 11),
            (6.3, 11),
            (6.48, 3),
            (8.62, 3),
            (8.83, -12),
            (9.5, -12),
            (9.65, 10),
            (10.38, 10),
            (10.72, 4),
        ),
        -8 * listen - 21 * think + 4 * snark + 2 * sin(phase * 3),
    )
    nod = curve(
        t,
        (0, 0),
        (0.72, 0),
        (0.91, 15),
        (1.2, -9),
        (1.5, 0),
        (1.92, 0),
        (2.04, 11),
        (2.22, 0),
        (4.38, 0),
        (4.6, 15),
        (5, -6),
        (5.3, 0),
        (6.29, 0),
        (6.56, 15),
        (6.9, 0),
        (8.25, 0),
        (8.54, 13),
        (8.83, -3),
        (9.13, 0),
    )
    arm = hold(t, 0.67, 1.21, 2.11, 2.61)
    finger = hold(t, 2.62, 3.06, 3.98, 4.44)
    palm = hold(t, 4.48, 5.00, 6.26, 6.76)
    cross = hold(t, 8.43, 9.07, 10.27, 10.85)
    cross2 = hold(t, 8.55, 9.19, 10.33, 10.94)
    gesture = "listen" if arm else "chin" if finger else "shrug"
    return Pose(
        Expression(listen, think, snark, laugh, grin, anger),
        phase,
        tuple(gaze),
        blink,
        nod,
        beat,
        opening,
        gesture,
        max(arm, finger, palm),
        cross,
        cross2,
        gleam=hold(t, 5.07, 5.22, 5.25, 5.49),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rgb", action="store_true", help="Вывести один цикл RGB24 в stdout")
    parser.add_argument("--frame", type=float, help="Момент в секундах для снимка")
    parser.add_argument("--output", type=Path, default=Path("vasya-e.png"))
    args = parser.parse_args()
    headless = args.rgb or args.frame is not None
    if headless:
        os.environ["SDL_VIDEODRIVER"] = "dummy"
    pg.display.init()
    screen = pg.display.set_mode(SIZE)
    pg.display.set_caption("Вася E")
    actor = Actor()
    if args.frame is not None:
        actor.paint(screen, demo_pose(args.frame % SECONDS))
        pg.image.save(screen, args.output)
        return
    if args.rgb:
        for frame in range(SECONDS * FPS):
            actor.paint(screen, demo_pose(frame / FPS))
            sys.stdout.buffer.write(pg.image.tostring(screen, "RGB"))
        return
    timer = pg.time.Clock()
    paused = False
    t = 0.0
    while True:
        dt = timer.tick(FPS) / 1000
        for event in pg.event.get():
            if event.type == pg.QUIT:
                return
            if event.type == pg.KEYDOWN:
                if event.key == pg.K_ESCAPE:
                    return
                if event.key == pg.K_SPACE:
                    paused = not paused
                if event.key in (pg.K_RIGHT, pg.K_LEFT):
                    paused = True
                    t += (1 if event.key == pg.K_RIGHT else -1) / FPS
        if not paused:
            t += dt
        actor.paint(screen, demo_pose(t % SECONDS))
        pg.display.flip()


if __name__ == "__main__":
    main()
