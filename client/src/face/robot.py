"""Лицо робота «Вася» из готовых PNG-слоёв (собраны из SVG-пакета: tools/build_face_assets.py).

Слои: корпус (base) + для каждой эмоции глаза / рот / значок. Дополнительно — закрытые глаза
(моргание) и кадры открытого рта (речь). Статичная часть (фон + корпус) собирается один раз;
каждый кадр — один большой blit и 2–4 маленьких слоя + свечение антенны.

Публичный API как у прежнего jarvis_face.JarvisFace: set_emotion, set_mouth_level,
set_listening_level, blink, draw(dt), атрибут screen.
"""

from __future__ import annotations

import json
import math
import os
import random
import time
from dataclasses import dataclass
from pathlib import Path

import pygame

LOGICAL_SIZE = (1280, 720)
ASSETS = Path(os.environ.get("VASYA_FACE_ASSETS",
                             Path(__file__).resolve().parents[2] / "assets" / "face" / "png"))

BG_CENTER = (16, 32, 44)
BG_EDGE = (3, 7, 11)
GRID = (60, 200, 230, 14)
CYAN = (70, 228, 242)
RED = (240, 84, 64)
ROBOT_FILL = 0.965  # доля высоты области, которую занимает робот


@dataclass(frozen=True)
class Face:
    base: str                 # эмоция-источник слоёв (имя из manifest.json)
    blinks: bool = False      # моргает ли
    speaking: bool = False    # рот анимируется по mouth_level
    pulse_extra: str = ""     # "listen" | "think" — пульсация значка
    antenna: str = "calm"     # calm | red | sleep | listen | speak | think | error


FACES: dict[str, Face] = {
    "neutral": Face("neutral", blinks=True),
    "happy": Face("happy"),
    "laugh": Face("laugh"),
    "sarcastic": Face("sarcastic"),
    "smug": Face("smug"),
    "thinking": Face("thinking", pulse_extra="think", antenna="think"),
    "curious": Face("curious", blinks=True),
    "surprised": Face("surprised"),
    "confused": Face("confused"),
    "insight": Face("insight"),
    "angry": Face("angry", antenna="red"),
    "irritated": Face("irritated"),
    "disgust": Face("disgust"),
    "sad": Face("sad"),
    "disappointed": Face("disappointed"),
    "tired": Face("tired"),
    "bored": Face("bored"),
    "sleep": Face("sleep", antenna="sleep"),
    "alert": Face("alert", blinks=True),
    "error": Face("error", antenna="error"),
    # служебные состояния ассистента
    "listening": Face("alert", blinks=True, pulse_extra="listen", antenna="listen"),
    "speaking": Face("neutral", blinks=True, speaking=True, antenna="speak"),
    "processing": Face("thinking", pulse_extra="think", antenna="think"),
}
EMOTIONS = tuple(FACES)


MIN_BRIGHTNESS = 10  # совсем чёрный экран выглядит как зависание


class RobotFace:
    def __init__(self, screen: pygame.Surface, assets: Path = ASSETS) -> None:
        self.screen = screen
        self.assets = Path(assets)
        self.manifest = json.loads((self.assets / "manifest.json").read_text(encoding="utf-8"))
        self.emotion = "neutral"
        self.mouth_level = 0.0
        self.listening_level = 0.0
        now = time.monotonic()
        self.next_blink = now + random.uniform(2.0, 4.0)
        self.blink_started: float | None = None
        self.blink_duration = 0.14
        self._cache_size: tuple[int, int] | None = None
        self._raw: dict[str, pygame.Surface] = {}
        self.brightness = 100
        self._dimmed_for: int | None = None

    # --- публичный API ----------------------------------------------------------------------

    def set_emotion(self, emotion: str) -> None:
        name = emotion.lower().strip()
        if name not in FACES:
            raise ValueError(f"Unknown emotion {emotion!r}. Allowed: {', '.join(EMOTIONS)}")
        self.emotion = name
        if not FACES[name].speaking:
            self.mouth_level = 0.0

    def set_mouth_level(self, level: float) -> None:
        self.mouth_level = max(0.0, min(1.0, float(level)))

    def set_listening_level(self, level: float) -> None:
        self.listening_level = max(0.0, min(1.0, float(level)))

    def blink(self) -> None:
        self.next_blink = time.monotonic()

    def set_brightness(self, percent: int) -> None:
        """Яркость лица 0..100 (MIN_BRIGHTNESS снизу). Слои затемняются один раз при смене —
        затемнение всего кадра 1080p на каждом кадре стоило на S905 ~140 мс (7 FPS)."""
        self.brightness = max(MIN_BRIGHTNESS, min(100, int(percent)))

    def draw(self, dt: float = 1 / 30) -> pygame.Surface:
        now = time.monotonic()
        self._ensure_cache()
        if self._dimmed_for != self.brightness:
            self._apply_brightness()
        face = FACES[self.emotion]
        parts = self.manifest["emotions"][face.base]
        self._update_blink(face, now)
        self.screen.blit(self._static, (0, 0))
        self._layer("blink_eyes" if self.blink_started is not None else parts["eyes"])
        if face.speaking:
            frames = self.manifest["speak"]
            self._layer(frames[min(len(frames) - 1, round(self.mouth_level * (len(frames) - 1)))])
        else:
            self._layer(parts["mouth"])
        if "extra" in parts:
            self._layer(parts["extra"], self._extra_alpha(face, now))
        self._draw_antenna(face, now)
        return self.screen

    # --- подготовка слоёв ---------------------------------------------------------------------

    def _ensure_cache(self) -> None:
        size = self.screen.get_size()
        if size == self._cache_size:
            return
        self._cache_size = size
        sw, sh = size
        built = self.manifest["size"]
        side = min(round(sh * ROBOT_FILL), sw)
        k = side / built
        ox = (sw - side) // 2
        oy = sh - side - (sh - side) // 3
        converted = pygame.display.get_surface() is not None
        self._layers: dict[str, tuple[pygame.Surface, tuple[int, int]]] = {}
        for name, (x, y) in self.manifest["layers"].items():
            surf = pygame.image.load(str(self.assets / f"{name}.png"))
            if k != 1.0:
                surf = pygame.transform.smoothscale(
                    surf, (max(1, round(surf.get_width() * k)), max(1, round(surf.get_height() * k))))
            if converted:
                surf = surf.convert_alpha()
            self._layers[name] = (surf, (ox + round(x * k), oy + round(y * k)))
        self._static = _background(size)
        base, pos = self._layers.pop("base")
        self._static.blit(base, pos)
        if converted:
            self._static = self._static.convert()
        ax, ay = self.manifest["antenna"]
        self._antenna = (ox + round(ax * k), oy + round(ay * k))
        r = max(4, round(side * 18 / self.manifest["view"]))
        # BLEND_RGB_ADD не учитывает set_alpha — готовим ступени яркости заранее
        self._halo = {c: [_halo(r, c, i / 10) for i in range(11)] for c in ("cyan", "red")}
        self._orig = (self._static, dict(self._layers), self._halo)
        self._dimmed_for = None

    def _apply_brightness(self) -> None:
        """Фон — сразу; слои и ореол — лениво при первом показе (меньше пауза и память)."""
        static, layers, halo = self._orig
        self._dimmed_for = self.brightness
        self._layers, self._halo = dict(layers), halo
        self._dim_cache: dict[object, pygame.Surface] = {}
        self._static = static if self.brightness >= 100 else _dim(static, self._dim_v())

    def _dim_v(self) -> int:
        return round(255 * self.brightness / 100)

    def _lit(self, key: object, surf: pygame.Surface) -> pygame.Surface:
        if self.brightness >= 100:
            return surf
        out = self._dim_cache.get(key)
        if out is None:
            out = self._dim_cache[key] = _dim(surf, self._dim_v())
        return out

    def _layer(self, name: str, alpha: int = 255) -> None:
        surf, pos = self._layers[name]
        surf = self._lit(name, surf)
        if alpha < 255:
            surf.set_alpha(alpha)
            self.screen.blit(surf, pos)
            surf.set_alpha(None)
        else:
            self.screen.blit(surf, pos)

    # --- анимация ---------------------------------------------------------------------------

    def _update_blink(self, face: Face, now: float) -> None:
        if not face.blinks:
            self.blink_started = None
            return
        if self.blink_started is None and now >= self.next_blink:
            self.blink_started = now
            self.next_blink = now + random.uniform(2.8, 6.0)
        elif self.blink_started is not None and now - self.blink_started > self.blink_duration:
            self.blink_started = None

    def _extra_alpha(self, face: Face, now: float) -> int:
        if face.pulse_extra == "listen":
            level = (0.35 + 0.65 * self.listening_level) * (0.75 + 0.25 * math.sin(now * 8))
            return int(255 * max(0.25, min(1.0, level)))
        if face.pulse_extra == "think":
            return int(255 * (0.45 + 0.55 * (0.5 + 0.5 * math.sin(now * 4))))
        return 255

    def _draw_antenna(self, face: Face, now: float) -> None:
        mode = face.antenna
        power = {
            "calm": 0.55 + 0.2 * math.sin(now * 2.0),
            "red": 0.6 + 0.4 * (0.5 + 0.5 * math.sin(now * 6)),
            "error": 1.0 if int(now * 6) % 2 else 0.25,
            "sleep": 0.2 + 0.1 * math.sin(now * 0.8),
            "listen": 0.45 + 0.55 * self.listening_level,
            "speak": 0.4 + 0.6 * self.mouth_level,
            "think": 0.5 + 0.5 * (0.5 + 0.5 * math.sin(now * 5)),
        }[mode]
        color = "red" if mode in ("red", "error") else "cyan"
        steps = self._halo[color]
        i = round(max(0.0, min(1.0, power)) * (len(steps) - 1))
        halo = self._lit((color, i), steps[i])
        x, y = self._antenna
        self.screen.blit(halo, (x - halo.get_width() // 2, y - halo.get_height() // 2),
                         special_flags=pygame.BLEND_RGB_ADD)


# --- статичные поверхности ----------------------------------------------------------------

def _dim(surf: pygame.Surface, v: int) -> pygame.Surface:
    """Копия с RGB, умноженным на v/255 (альфа не меняется)."""
    out = surf.copy()
    out.fill((v, v, v), special_flags=pygame.BLEND_RGB_MULT)
    return out


def _background(size: tuple[int, int]) -> pygame.Surface:
    """Тёмно-синий радиальный градиент + еле заметная сетка (неоновый UI референса)."""
    w, h = size
    small = pygame.Surface((64, 36))
    for y in range(36):
        for x in range(64):
            d = min(1.0, math.hypot((x - 32) / 32, (y - 16) / 26))
            small.set_at((x, y), tuple(int(c + (e - c) * d) for c, e in zip(BG_CENTER, BG_EDGE)))
    bg = pygame.transform.smoothscale(small, (w, h))
    grid = pygame.Surface((w, h), pygame.SRCALPHA)
    step = max(16, h // 18)
    for x in range(0, w, step):
        pygame.draw.line(grid, GRID, (x, 0), (x, h))
    for y in range(0, h, step):
        pygame.draw.line(grid, GRID, (0, y), (w, y))
    bg.blit(grid, (0, 0))
    return bg


def _halo(r: int, color: str, power: float) -> pygame.Surface:
    """Свечение шарика антенны яркостью power (0..1); выводится сложением (BLEND_RGB_ADD)."""
    base = CYAN if color == "cyan" else RED
    size = r * 7
    s = pygame.Surface((size, size))
    c = size // 2
    for i in range(c, 0, -1):
        t = i / c
        k = power * (1.0 if color == "red" and t < 0.3 else (1 - t) ** 2.2)
        pygame.draw.circle(s, tuple(int(v * k) for v in base), (c, c), i)
    return s
