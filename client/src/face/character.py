"""Многослойный персонаж E для Pygame. Поза и время приходят от face.motion."""

from __future__ import annotations

import json
import os
from math import cos, pi, sin
from pathlib import Path

import pygame as pg

from .motion import Pose, ramp
from .robot import MIN_BRIGHTNESS
from .transform import load_transform, start_transform

ART = Path(__file__).resolve().parents[2] / "assets" / "vasya_e"
V = pg.Vector2
INK = "#090715"
FAST = os.getenv("VASYA_FACE_FAST") == "1"
S = 1 if FAST else 2
LIGHTS = {
    "red": "#fc2945",
    "blue": "#28ceff",
    "green": "#30ffbe",
    "amber": "#ffc641",
    "error": "#ff5328",
    "off": "#413855",
}


def mix(a: float, b: float, u: float) -> float:
    return a + (b - a) * u


def _polygon(surf, color, points, line=0):
    coords = [(round(x * S), round(y * S)) for x, y in points]
    pg.draw.polygon(surf, color, coords)
    if line:
        pg.draw.lines(surf, INK, True, coords, round(S * line))


def _stroke(surf, color, points, width):
    pg.draw.lines(
        surf, color, False, [(round(x * S), round(y * S)) for x, y in points], max(1, round(width * S))
    )


def _oval(surf, color, x, y, w, h, line=0):
    rect = pg.Rect(round((x - w) * S), round((y - h) * S), round(w * 2 * S), round(h * 2 * S))
    pg.draw.ellipse(surf, color, rect)
    if line:
        pg.draw.ellipse(surf, INK, rect, round(line * S))


def _lit(sprite, value):
    if value < 255:
        sprite.fill((value,) * 3, special_flags=pg.BLEND_RGB_MULT)
    return sprite


class Actor:
    """Один комплект ресурсов на разрешение. Движение в координатах макета 1280×720."""

    def __init__(self, *, effects: bool = True, assets: Path = ART) -> None:
        self.effects = effects
        self._transform = None if FAST else load_transform()
        self.rig = json.loads((assets / "rig.json").read_text(encoding="utf-8"))
        self.size = V(self.rig["size"])
        self.neutral = self.rig["neutral"]
        missing = {"body", "listen", "right_hand", "think", "shrug"} - self.rig["parts"].keys()
        if missing:
            raise ValueError(f"В rig.json нет деталей: {sorted(missing)}")
        self._key = None
        self._hands = {}
        self._halos = {}
        self._lounge = pg.image.load(assets / "lounge.png").convert()
        atlas = pg.image.load(assets / self.rig["atlas"]).convert_alpha()
        self.parts = {}
        self.pivots = {}
        for name, spec in self.rig["parts"].items():
            cut = atlas.subsurface(spec["rect"])
            self.parts[name] = pg.transform.flip(cut, True, False) if spec.get("flip") else cut.copy()
            self.pivots[name] = V(spec["pivot"])
        self.tip = V(self.rig["parts"]["think"]["tip"])
        self.head_pivot = V(self.rig["head"]["pivot"])
        self.bounds = pg.Rect([v * S for v in self.rig["head"]["bounds"]])
        canvas = (512 * S, 400 * S)

        def load(name):
            raw = pg.image.load(assets / self.rig[name]["file"]).convert_alpha()
            image = pg.transform.smoothscale(raw, canvas)
            bounds = image.get_bounding_rect()
            if not bounds:
                raise ValueError(f"Пустой слой {name}")
            return image.subsurface(bounds).copy(), bounds.topleft

        self.head, self.head_origin = load("head")
        self.jaw, self.jaw_origin = load("jaw")
        self.face = pg.Surface(canvas, pg.SRCALPHA)
        self.eye = pg.Surface((120 * S, 120 * S), pg.SRCALPHA)
        self.mask = self.eye.copy()
        self.orb = self.eye.copy()
        _oval(self.orb, INK, 60, 60, 53, 53)
        for i in range(47):
            a = i / 46
            shade = pg.Color("#ffe2b7").lerp(pg.Color("#fff7dc"), a)
            _oval(self.orb, shade, 60 - 8 * a, 60 + 5 * a, 49 - i, 49 - i)
        _oval(self.orb, "#fffbee", 40, 39, 8, 13)
        self.orb_border = self.eye.copy()
        _oval(self.orb_border, "#636799", 60, 60, 53, 53, 4)
        _oval(self.orb_border, "#818bbb", 60, 55, 48, 44)
        _oval(self.orb_border, "#b6bee4", 55, 29, 23, 12)
        _oval(self.orb_border, "#838dbd", 56, 35, 27, 13)

    def _layout(self, screen, brightness):
        width, height = screen.get_size()
        key = width, height, max(brightness, MIN_BRIGHTNESS)
        if self._key == key:
            return
        self._key = key
        self.value = round(255 * key[2] / 100)
        self.scale = min(width / self.size.x, height / self.size.y)
        self.offset = (V(width, height) - self.size * self.scale) * 0.5
        cover = max(width / self.size.x, height / self.size.y)
        size = [max(1, round(v * cover) + 24) for v in self.size]
        self.bg = _lit(pg.transform.smoothscale(self._lounge, size), self.value)
        self.origin = (V(width, height) - V(size)) * 0.5
        body = self.parts["body"]
        self.body = _lit(
            pg.transform.smoothscale(body, [max(1, round(v * self.scale)) for v in body.get_size()]),
            self.value,
        )
        self._hands.clear()
        self._halos.clear()

    def _point(self, xy):
        return self.offset + V(xy) * self.scale

    def _hand(self, screen, name, at, angle, zoom):
        # Ограничиваем число кэшированных ракурсов даже в долгом диалоге.
        angle = round(angle)
        key = name, angle, zoom
        if key not in self._hands:
            if len(self._hands) >= 18:
                self._hands.pop(next(iter(self._hands)))
            src = self.parts[name]
            sprite = pg.transform.rotozoom(src, angle, zoom * self.scale)
            delta = (V(src.get_size()) * 0.5 - self.pivots[name]).rotate(-angle) * zoom
            self._hands[key] = (_lit(sprite, self.value), delta)
        sprite, delta = self._hands[key]
        screen.blit(sprite, sprite.get_rect(center=self._point(at + delta)))

    def _circle(self, screen, color, at, radius):
        shade = pg.Color("black").lerp(pg.Color(color), self.value / 255)
        pg.draw.circle(screen, shade, self._point(at), max(1, round(radius * self.scale)))

    def _glow(self, at, light, level):
        if light not in self._halos:
            halo = pg.Surface((84 * S, 84 * S), pg.SRCALPHA)
            rgb = pg.Color(LIGHTS[light])[:3]
            for r in range(42, 0, -1):
                pg.draw.circle(halo, (*rgb, int(128 * (1 - r / 42) ** 2)), (42 * S, 42 * S), r * S)
            self._halos[light] = halo
        glow = self._halos[light]
        glow.set_alpha(round(115 + 140 * level))
        self.face.blit(glow, glow.get_rect(center=at * S))

    def _draw_eye(self, x, y, gaze, height, tilt, blink, laugh):
        # Зрачок и блик остаются внутри выреза между веками.
        layer = self.eye
        layer.fill((0, 0, 0, 0))
        layer.blit(self.orb, (0, 0))
        px, py = V(60, 60) + gaze
        py = max(py, height + 9 + gaze.x * tilt)
        py = min(py, 87)
        pg.draw.rect(layer, INK, ((px - 5) * S, (py - 12) * S, 11 * S, 22 * S), border_radius=4)
        self.mask.fill((0, 0, 0, 0))
        top, bottom = [], []
        for dx in range(-55, 56):
            mid = 63 + dx * tilt + (9 - 22 * laugh) * (1 - (dx / 55) ** 2)
            lid = mix(height + dx * tilt, mid, blink)
            top.append((60 + dx, lid))
            bottom.append((60 + dx, mix(122, mid + 1, blink)))
        _polygon(self.mask, "white", top + bottom[::-1])
        layer.blit(self.mask, (0, 0), special_flags=pg.BLEND_RGBA_MULT)
        edge = [p for p in top if (p[0] - 60) ** 2 + (p[1] - 60) ** 2 < 51**2]
        if len(edge) > 1:
            _stroke(layer, INK, edge, 3.5)
        at = (round((x - 60) * S), round((y - 60) * S))
        self.face.blit(self.orb_border, at)
        self.face.blit(layer, at)

    def _brow(self, x, y, sign, slope, arch):
        # Локальное направление от переносицы к виску.
        def point(i, dy):
            return x + sign * i, y + dy + slope * i - arch * sin(pi * i / 110)

        top = [point(i, -27 - 5 * sin(i * pi / 110)) for i in range(0, 111, 5)]
        lower = [point(i, -2 * (i / 110) ** 2) for i in range(110, -1, -5)]
        _polygon(self.face, "#0f0d28", [(a, b + 6) for a, b in top + lower], 3)
        _polygon(self.face, "#364477", top + lower, 3)
        _polygon(self.face, "#5666a4", [point(4, -24), point(9, -1), point(34, -3), point(21, -29)])
        _stroke(self.face, "#b2d2fb", [(a, b + 2) for a, b in top[1:-1]], 1.7)
        _stroke(self.face, "#fda5cd", [(a, b + 3) for a, b in top[-6:-1]], 2.5)

    def _mouth(self, pose):
        expr = pose.expression
        grin, laugh, thought, anger = expr.grin, expr.laugh, expr.think, expr.anger
        opening = pose.opening
        x0 = 174 + 33 * thought + 6 * anger + 14 * expr.yaw
        width = 141 + 12 * grin - 90 * thought
        upper, lower = [], []
        gap = 2 + 40 * grin + 48 * opening + 24 * anger
        lips = pose.mouth
        if not lips and expr.wide > 0.35:
            surprise = ramp(expr.wide, 0.35, 1.0) * (1 - grin)
            width = mix(width, 65, surprise)
            x0 = mix(x0, 211, surprise)
            gap = mix(gap, 54, surprise)
        else:
            surprise = 0.0
        if lips:
            width, gap = lips.width, lips.gap
            x0 = 246 + 14 * expr.yaw - width * 0.5
        for i in range(61):
            u = i / 60
            bulge = 4 * u * (1 - u)
            x = x0 + u * width
            y = 248 - 32 * u * (1 - thought) + 10 * bulge
            y -= grin * (10 + 9 * u) + 13 * laugh + 27 * thought * bulge
            y += 13 * thought * u + anger * (9 + 32 * u - 49 * bulge)
            y += (36 * u - 35 * bulge + 9) * expr.sad
            y = mix(y, 245 - 25 * bulge, surprise)
            if lips:
                y = 244 - (12 + grin * 12) * u + lips.curve * bulge - gap * 0.24
                y += (anger + expr.sad) * (9 - 17 * bulge)
            upper.append((x, y))
            lower.append((x, y + gap * bulge**0.72))
        f = self.face
        _stroke(f, "#c0c9ec", [(x, y + 3) for x, y in lower[2:-1]], 2.2)
        _polygon(f, "#140a16", upper + lower[::-1], 3)
        if gap > 6:

            def strip(a, b, start, end, color, outline=0):
                span = range(start, end + 1)

                def edge(k):
                    return [(upper[j][0], mix(upper[j][1], lower[j][1], k)) for j in span]

                _polygon(f, color, edge(a) + edge(b)[::-1], outline)

            teeth = min(1.0, 33 / gap) if gap > 46 else mix(1.0, 33 / 46, ramp(gap, 42, 46))
            if lips:
                teeth = lips.teeth
            else:
                teeth = mix(teeth, 0.12, surprise)
            strip(0.03, teeth, 1, 59, "#ffebbf")
            strip(0.03, teeth * 0.2, 1, 59, "#e8b884")
            for j in (9, 20, 32, 44, 54):
                x, y = upper[j]
                _stroke(f, "#42221b", [(x, y), (x - 2, mix(y, lower[j][1], teeth))], 1.4)
            if opening > 0.18:
                strip(0.81, 0.99, 17, 50, "#b53956")
                strip(0.87, 0.99, 25, 48, "#ff6b7a")
            start = 1 - min(0.42 if lips else 0.58, (10 if lips else 18) / gap)
            strip(start, 1, 32, 44, "#e48719", 1.6)
            strip(start + 0.03, 0.97, 33, 41, "#ffbf3c")
            strip(start + 0.04, 0.92, 35, 37, "#fff2af")
            _stroke(
                f,
                "#fffce9",
                [
                    (upper[32][0] + 3, mix(upper[32][1], lower[32][1], start) + 2),
                    (upper[44][0] - 2, mix(upper[44][1], lower[44][1], start) + 2),
                ],
                1,
            )
            _stroke(f, INK, upper, 3)
            _stroke(f, INK, lower, 3)
            if grin > 0.9:
                gleam = pose.gleam if self.effects else 0.0
                if gleam:
                    x, y = lower[38]
                    y -= 12
                    r = 14 * gleam
                    _polygon(
                        f,
                        "#fffdec",
                        [
                            (x + r * cos(a * pi / 4) * v, y + r * sin(a * pi / 4) * v)
                            for a, v in enumerate([1, 0.22, 1.25, 0.22] * 2)
                        ],
                    )
        if thought + anger + expr.sad < 0.3 and width > 100:
            x, y = upper[-1]
            _stroke(f, INK, [(x - 6, y - 3), (x, y - 3), (x + 5, y), (x + 8, y + 6)], 2.7)

    def _antenna(self, bend, pose):
        base = V(258, 80)
        elbow = base + V(8, -30).rotate(bend)
        bulb = elbow + V(57, -15).rotate(bend * 1.35)
        for color, w in [(INK, 12), ("#716194", 7), ("#d7ebff", 2)]:
            _stroke(self.face, color, [base, elbow, bulb], w)
        _polygon(self.face, "#87588a", [(244, 76), (248, 60), (273, 62), (273, 76)], 3)
        if self.effects and pose.light != "off":
            self._glow(bulb, pose.light, pose.pulse)
        tint = pg.Color(LIGHTS[pose.light])
        _oval(self.face, tint.lerp(pg.Color(INK), 0.4), *bulb, 16, 16, 2.5)
        _oval(self.face, tint, *(bulb + V(-2, -3)), 12, 10)
        _oval(self.face, "#fffbed", *(bulb + V(-4, -7)), 6, 4)

    def paint(self, screen: pg.Surface, pose: Pose, brightness: int = 100) -> None:
        self._layout(screen, brightness)
        e = pose.expression
        listen, think, snark, laugh, anger, grin = e.listen, e.think, e.snark, e.laugh, e.anger, e.grin
        phase, nod, blink = pose.phase, pose.nod, pose.blink
        beat, opening, gaze = pose.beat, pose.opening, V(pose.gaze)
        parallax = V(-5 * sin(phase * 2) - 4 * e.yaw, 2 * sin(phase * 3)) if self.effects else V()
        tilt = (
            e.tilt
            - 5 * anger
            + 1.6 * sin(phase * 2)
            + 15 * listen
            - 9 * think
            - 10 * snark
            + (9 + 2 * beat) * laugh
        )
        low, high = self.rig["head"]["tilt"]
        tilt = min(high, max(low, tilt))
        home_x, home_y = self.neutral["body"]
        dx, dy = self.neutral["head_offset"]
        bodyx = home_x - 22 * listen + 10 * snark + 4 * sin(phase)
        bodyy = (
            home_y
            + 5 * cos(phase * 3)
            + (7 * beat - 4) * laugh
            - 14 * anger
            + 16 * e.sleep
            - 10 * pose.lift
        )
        center = V(
            bodyx + dx - 53 * listen + 35 * think + 48 * snark + 11 * sin(phase * 2),
            bodyy
            + dy
            + nod
            + 12 * think
            + 13 * listen
            + (8 * beat - 3) * laugh
            + 27 * anger
            + 23 * e.sleep
            + 10 * e.tired,
        )
        scale = self.neutral["scale"] + 0.045 * snark + 0.06 * listen - 0.07 * laugh + 0.04 * anger

        def local(x, y):
            return center + (V(x, y) - self.head_pivot).rotate(-tilt) * scale

        # Руки проходят за плечевыми чашками, кисти и предплечье идут перед ними.

        lift, cross, cross2 = pose.lift, pose.cross, pose.cross2
        if pose.gesture == "listen":
            hand, angle, zoom = "listen", 6 + 10 * listen, 0.52
            target = local(98, 237)
        elif pose.gesture == "chin":
            hand, angle, zoom = "think", -4 - tilt * 0.24, 0.5
            target = local(201, 290 + 35 * opening) - (self.tip - self.pivots[hand]).rotate(-angle) * zoom
        else:
            hand, angle, zoom = "shrug", -10 + 9 * sin(phase * 5), 0.51
            target = V(353 + 13 * sin(phase * 4), 460 + 13 * cos(phase * 6))
        wrist = V(bodyx - 227, 1010).lerp(target, lift) - V(300 * lift * (1 - lift), 0)
        elbow = V(bodyx - 351 - 48 * lift, bodyy + 337 - 166 * lift).lerp(
            V(bodyx - 225, bodyy + 223), cross
        )
        right_elbow = V(bodyx + 341 + 13 * sin(phase * 2), bodyy + 350).lerp(
            V(bodyx + 218, bodyy + 217), cross2
        )
        sx, sy = self.neutral["shoulder"]
        root = V(bodyx - sx, bodyy + sy)
        f = self.face
        f.fill((0, 0, 0, 0))
        self._antenna(
            4 * sin(phase * 4) + 6 * listen + laugh * beat * 7 + 0.4 * nod + 3 * anger + pose.spring, pose
        )
        f.blit(self.head, self.head_origin)
        travel = round(min(self.rig["jaw"]["max_travel"], 35 * opening + 5 * grin) * S)
        x, y = self.jaw_origin
        f.blit(self.jaw, (x, y + travel))
        self._mouth(pose)
        for sign in (-1, 1):
            left = sign == -1
            openness = (
                59
                + 23 * e.tired
                - max(36 * e.wide, pose.lid_lift)
                - 44 * listen
                - 18 * think
                - 29 * laugh
                + (8 * think - 12 * snark if left else 10 * listen + 2 * snark)
            )
            x = 253 + sign * (49 - 3 * abs(e.yaw)) + gaze.x * 0.38 + e.yaw * 22
            y = 156 + sign * 3
            eye_gaze = gaze + V(-sign * 6, 2)
            slope = (-0.22 if left else -0.04) - 0.19 * anger + 0.29 * e.sad
            self._draw_eye(x, y, eye_gaze, openness - 9 + 8 * anger, sign * slope * 0.6, blink, laugh)
            high = snark if left else think
            self._brow(
                x - sign * 49,
                y + openness - 66 + 19 * anger,
                sign,
                slope,
                high * 14 + 6 * listen + 11 * laugh,
            )
        # Сначала обрезаем прозрачное поле, затем сглаживаем поворот.
        sub = f.subsurface(self.bounds)
        pending = None
        if self._transform:
            pending = start_transform(self._transform, sub, tilt, scale, self.scale, S)

        # Пока C читает только слой головы, Pygame рисует остальную сцену.
        try:
            screen.blit(self.bg, self.origin + parallax)
            self._tube(screen, root, V(bodyx - 343, bodyy + 74), elbow, 39)
            self._tube(
                screen, V(bodyx + sx, bodyy + sy), V(bodyx + 431 + 50 * anger, bodyy + 88), right_elbow, 39
            )
            screen.blit(self.body, self._point(V(bodyx, bodyy) - self.pivots["body"]))
            self._tube(screen, V(bodyx, bodyy + 43), V(bodyx, bodyy - 7), local(244, 255), 53)
        finally:
            # До следующего f.fill() рабочий поток должен освободить слой.
            final = pending[0] if pending and pending[1].result() else None
        if FAST:
            # На S905 избегаем двойного сглаживания большого прозрачного слоя.
            turned = pg.transform.rotate(sub, tilt)
            final = pg.transform.scale(turned, [max(1, round(i * scale * self.scale))
                                                for i in turned.get_size()])
        elif final is None:
            turned = pg.transform.rotozoom(sub, tilt, 1.0) if abs(tilt) > 0.01 else sub
            final = pg.transform.smoothscale(
                turned, [max(1, round(i * scale * self.scale / S)) for i in turned.get_size()]
            )
        at = self._point(center + (V(self.bounds.center) / S - self.head_pivot).rotate(-tilt) * scale)
        screen.blit(_lit(final, self.value), final.get_rect(center=at))
        if cross > 0:
            self._fold(screen, elbow, bodyx, bodyy, cross, 1)
        if cross2 > 0:
            self._fold(screen, right_elbow, bodyx, bodyy, cross2, -1)
        if lift > 0:
            self._tube(screen, elbow, elbow.lerp(wrist, 0.53) + V(-30, 0), wrist, 36)
            for rad, color in [
                (42, INK),
                (38, "#464367"),
                (31, INK),
                (27, "#726b95"),
                (21, "#383755"),
                (10, "#969acc"),
            ]:
                self._circle(screen, color, elbow, rad)
            self._circle(screen, "#eee8fc", elbow + V(-5, -6), 4)
            self._hand(screen, hand, wrist, angle, zoom)

    def _fold(self, screen, elbow, x, y, amount, side):
        wrist = V(x - side * 142, 1005).lerp(V(x + side * 163, y + 156 + side * 18), amount)
        self._tube(screen, elbow, elbow.lerp(wrist, 0.5) + V(0, -45), wrist, 44)
        for radius, color in ((45, INK), (40, "#534566"), (34, "#30243e"), (25, "#584d71")):
            self._circle(screen, color, elbow, radius)
        self._hand(screen, "right_hand" if side == 1 else "listen", wrist, -side * (26 + amount * 46), 0.37)

    def _tube(self, screen, a, b, c, radius):
        _tube(screen, self._point(a), self._point(b), self._point(c), radius * self.scale, self.value)


def _tube(screen, a, b, c, radius, value):
    """Гофра вдоль квадратичной кривой, с поперечными кольцами."""
    count = max(3, round((a.distance_to(b) + b.distance_to(c)) / max(1, radius * 0.62)))
    axis = [a.lerp(b, i / count).lerp(b.lerp(c, i / count), i / count) for i in range(count + 1)]
    normals = []
    for i in range(count + 1):
        v = axis[min(i + 1, count)] - axis[max(i - 1, 0)]
        normals.append(v.normalize().rotate(90) if v.length_squared() else V(1, 0))
    for w, col, off in [
        (1, INK, 0),
        (0.9, "#30213d", 0),
        (0.73, "#4c3f59", 0.16),
        (0.52, "#5c5166", 0.28),
        (0.38, "#665b71", 0.31),
        (0.21, "#716481", 0.46),
        (0.09, "#8b7e9a", 0.47),
        (0.036, "#ef88ac", 0.81),
    ]:
        col = pg.Color("black").lerp(pg.Color(col), value / 255)
        side = [p + n * radius * (w + off) for p, n in zip(axis, normals)]
        edge = [p + n * radius * (off - w) for p, n in zip(axis, normals)]
        pg.draw.polygon(screen, col, side + edge[::-1])
        pg.draw.aalines(screen, col, True, side + edge[::-1])
    for p, n in zip(axis[1:-1], normals[1:-1]):
        ring = [p - n * radius, p + n.rotate(-9) * radius * 0.3, p + n * radius]
        pg.draw.lines(screen, INK, False, ring, 2)
        pg.draw.aalines(screen, INK, False, ring)
