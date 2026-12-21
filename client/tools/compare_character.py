"""Пять секунд одной позы. Слева рисунок E, справа проекция гранёной 3D-оболочки."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from math import cos, radians, sin
from pathlib import Path

os.environ["SDL_VIDEODRIVER"] = "dummy"
os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import itertools

import pygame as pg
from face.character import INK, Actor, S, _oval, _polygon, _stroke
from face.motion import Expression, Pose, hold


def shell(degrees: int) -> tuple[pg.Surface, pg.Surface]:
    """Ортографическая проекция с параллельным светом. Поворот вокруг вертикали."""
    a = radians(degrees)

    def project(x, y, z):
        depth = z * cos(a) + x * sin(a)
        return 256 + x * cos(a) - z * sin(a), y + depth * 0.068

    # Сечения головы и крышки. Передние рёбра закруглены.
    def ring(y, w, d):
        return [
            project(x * w, y, z * d)
            for x, z in [
                (-1, -0.6),
                (-1, 0.62),
                (-0.92, 0.86),
                (-0.78, 1),
                (0.78, 1),
                (0.92, 0.86),
                (1, 0.62),
                (1, -0.6),
            ]
        ]

    def build(profile):
        sprite = pg.Surface((512 * S, 400 * S), pg.SRCALPHA)
        rings = [ring(*row) for row in profile]
        for i in (6, 5, 4, 0, 1, 2, 3):
            for top, bottom in itertools.pairwise(rings):
                nx = top[i + 1][1] - top[i][1]
                nz = (top[i + 1][0] - top[i][0]) * 0.068
                if nz < 0:
                    continue
                length = max(0.001, (nx * nx + nz * nz) ** 0.5)
                specular = (max(0.0, (0.61 * nx + 0.79 * nz) / length)) ** 14
                shade = pg.Color("#343057").lerp(pg.Color("#a6b7ea"), max(0.0, nz / length) ** 2 * 0.81)
                shade = shade.lerp(pg.Color("#f0eeff"), specular * 0.84)
                if nx < -0.85 * length:
                    shade = shade.lerp(pg.Color("#ec85ac"), 0.58)
                _polygon(sprite, shade, [top[i], top[i + 1], bottom[i + 1], bottom[i]])
            if i in (0, 1, 4, 6):
                _stroke(sprite, "#f9bdce" if i >= 4 else "#e9f7ff", [r[i] for r in rings], 1.7)
        front = [min(r, key=lambda p: p[0]) for r in rings]
        back = [max(r, key=lambda p: p[0]) for r in rings]
        _stroke(sprite, INK, front, 4)
        _stroke(sprite, INK, back, 4)
        _polygon(sprite, "#a4aad5", rings[0], 3)
        _stroke(sprite, INK, rings[-1][1:7], 3)
        return sprite

    head = build([(72, 57, 54), (174, 104, 81), (220, 106, 84), (307, 89, 74)])
    jaw = build([(278, 91, 75), (312, 91, 75), (320, 86, 71)])
    pin = project(91, 298, 24)
    for radius, color in ((19, INK), (16, "#9fa6d7"), (12, INK), (10, "#595789")):
        _oval(jaw, color, *pin, radius * (0.4 + 0.58 * sin(a)), radius)
    return head, jaw


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    pg.display.init()
    pg.display.set_mode((1, 1))
    paper, geometric = Actor(), Actor()
    geometric.head_origin = geometric.jaw_origin = (0, 0)
    # Временные ракурсы нужны только для этой записи. Не загружаются клиентом.
    angles = {deg: shell(deg) for deg in range(0, 43, 2)}
    frame = pg.Surface((1600, 450))
    left, right = pg.Surface((800, 450)), pg.Surface((800, 450))
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-y",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        "1600x450",
        "-r",
        "30",
        "-i",
        "pipe:0",
        "-c:v",
        "libx264",
        "-threads",
        "4",
        "-pix_fmt",
        "yuv420p",
        "-crf",
        "17",
        "-movflags",
        "+faststart",
        str(args.output / "turn.mp4"),
    ]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE) as video:
        for i in range(150):
            t = i / 30
            turn = hold(t, 0.35, 1.77, 3.78, 4.76)
            grin = hold(t, 1.1, 2.04, 3.85, 4.44)
            lift = hold(t, 1.45, 2.17, 3.46, 4.0)
            geometric.head, geometric.jaw = angles[round(turn * 21) * 2]
            for actor, screen, depth in ((paper, left, 1.0), (geometric, right, 1.58)):
                expr = Expression(yaw=-turn * depth, grin=grin, snark=0.75 * grin, tired=0.46 * turn)
                pose = Pose(
                    expr,
                    t * 0.4,
                    (-16 * turn, 2),
                    hold(t, 0.51, 0.59, 0.64, 0.75),
                    0,
                    0,
                    0,
                    "chin",
                    lift,
                    gleam=hold(t, 2.4, 2.56, 2.6, 2.74),
                )
                actor.paint(screen, pose)
            frame.blit(left, (0, 0))
            frame.blit(right, (800, 0))
            if i == 77:
                pg.image.save(frame, args.output / "turn.png")
            video.stdin.write(pg.image.tostring(frame, "RGB"))
    if video.returncode:
        raise subprocess.CalledProcessError(video.returncode, cmd)


if __name__ == "__main__":
    main()
