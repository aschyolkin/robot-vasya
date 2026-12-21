from __future__ import annotations

import math
import random
import time
from pathlib import Path

import pygame
import pygame.gfxdraw


LOGICAL_SIZE = (1280, 720)
CYAN = (0, 224, 235)
CYAN_SOFT = (0, 135, 148)
DARK = (8, 13, 15)
WHITE = (246, 248, 249)
BLACK = (3, 6, 7)

EMOTIONS = (
    "neutral", "happy", "surprised", "thinking", "curious",
    "doubt", "serious", "irritated", "sad", "tired",
    "wink", "laugh", "listening", "speaking", "processing",
    "angry", "sarcastic",
)
ANGER_RED = (235, 88, 72)


class JarvisFace:
    """Pygame face renderer. All geometry is drawn at 1280x720 then scaled."""

    def __init__(self, screen: pygame.Surface, asset_dir: str | Path | None = None):
        self.screen = screen
        self.canvas = pygame.Surface(LOGICAL_SIZE).convert()
        self.asset_dir = Path(asset_dir) if asset_dir else Path(__file__).resolve().parent.parent / "assets"
        self.base = pygame.image.load(str(self.asset_dir / "base.png")).convert()
        # The single orb antenna is baked into base.png; paint it out — antennas are drawn live.
        self.base.fill((2, 5, 6), pygame.Rect(560, 0, 160, 182))
        self.emotion = "neutral"
        self.mouth_level = 0.0
        self.listening_level = 0.0
        self.started_at = time.monotonic()
        self.last_blink = self.started_at + random.uniform(2.0, 4.0)
        self.blink_started: float | None = None
        self.blink_duration = 0.16
        self.pupil_offset = [0.0, 0.0]
        self.target_pupil_offset = [0.0, 0.0]
        self.last_idle_look = self.started_at
        self.font = pygame.font.Font(None, 25)
        self.show_debug_label = False

    def set_emotion(self, emotion: str) -> None:
        emotion = emotion.lower().strip()
        if emotion not in EMOTIONS:
            raise ValueError(f"Unknown emotion {emotion!r}. Allowed: {', '.join(EMOTIONS)}")
        self.emotion = emotion
        if emotion == "listening":
            self.listening_level = 0.25
        elif emotion != "speaking":
            self.mouth_level = 0.0

    def set_mouth_level(self, level: float) -> None:
        """Set mouth opening from 0.0 (closed) to 1.0 (fully open)."""
        self.mouth_level = max(0.0, min(1.0, float(level)))

    def blink(self) -> None:
        """Request an immediate blink (applies on the next draw)."""
        self.last_blink = time.monotonic()

    def set_listening_level(self, level: float) -> None:
        """Set side sound-wave intensity from 0.0 to 1.0."""
        self.listening_level = max(0.0, min(1.0, float(level)))

    def _update_idle_motion(self, now: float, dt: float) -> None:
        if self.emotion in ("neutral", "curious", "thinking", "doubt", "listening"):
            if now - self.last_idle_look > random.uniform(2.4, 4.8):
                self.target_pupil_offset = [random.uniform(-12, 12), random.uniform(-7, 7)]
                self.last_idle_look = now
        else:
            self.target_pupil_offset = [0.0, 0.0]
        k = min(1.0, dt * 5.5)
        self.pupil_offset[0] += (self.target_pupil_offset[0] - self.pupil_offset[0]) * k
        self.pupil_offset[1] += (self.target_pupil_offset[1] - self.pupil_offset[1]) * k

        if self.emotion in ("neutral", "curious", "listening", "serious") and now >= self.last_blink:
            self.blink_started = now
            self.last_blink = now + random.uniform(2.8, 6.0)
        if self.blink_started is not None and now - self.blink_started > self.blink_duration:
            self.blink_started = None

    def _blink_amount(self, now: float) -> float:
        if self.blink_started is None:
            return 0.0
        p = max(0.0, min(1.0, (now - self.blink_started) / self.blink_duration))
        return math.sin(math.pi * p)

    @staticmethod
    def _poly(surface: pygame.Surface, points, color, width=0):
        pts = [(int(x), int(y)) for x, y in points]
        if width == 0:
            pygame.gfxdraw.filled_polygon(surface, pts, color)
            pygame.gfxdraw.aapolygon(surface, pts, color)
        else:
            pygame.draw.lines(surface, color, False, pts, width)

    @staticmethod
    def _aa_circle(surface: pygame.Surface, center, radius, color):
        x, y = int(center[0]), int(center[1])
        r = max(1, int(radius))
        pygame.gfxdraw.filled_circle(surface, x, y, r, color)
        pygame.gfxdraw.aacircle(surface, x, y, r, color)

    def _draw_eye(self, center, pupil_offset, eye_scale=1.0, lid=0.0,
                  lid_slope=0.0, closed=False, wink=False):
        x, y = center
        if closed or wink:
            # Closed eye: a thick curved/angled lid line.
            pts = [(x - 61, y + 5), (x - 35, y + 13), (x, y + 16), (x + 35, y + 13), (x + 61, y + 5)]
            pygame.draw.lines(self.canvas, (16, 22, 25), False, pts, 15)
            pygame.draw.lines(self.canvas, (0, 205, 216), False, [(x - 50, y + 2), (x, y + 11), (x + 50, y + 2)], 4)
            return

        rx = int(65 * eye_scale)
        ry = int(66 * eye_scale)
        self._aa_circle(self.canvas, (x, y), rx + 7, (13, 18, 20))
        pygame.draw.ellipse(self.canvas, WHITE, (x - rx, y - ry, rx * 2, ry * 2))
        pygame.draw.ellipse(self.canvas, (15, 20, 22), (x - rx, y - ry, rx * 2, ry * 2), 5)

        px = x + pupil_offset[0]
        py = y + pupil_offset[1]
        pr = int(34 * eye_scale)
        self._aa_circle(self.canvas, (px, py + 7), pr, BLACK)
        self._aa_circle(self.canvas, (px + 11, py - 8), max(4, int(7 * eye_scale)), (255, 255, 255))

        if lid > 0:
            self._draw_lid(x, y, rx, ry, lid, lid_slope)

    def _draw_lid(self, x, y, rx, ry, lid, slope):
        """Upper lid clipped to the eye white, with a curved lower edge.

        lid: 0..1 share of the eye covered at the centre. slope: -1..1, positive lowers the
        inner corner (towards the nose) — angry; negative lowers the outer corner — sad/tired.
        """
        inner = 1 if x < LOGICAL_SIZE[0] // 2 else -1  # +dx points to the nose for the left eye
        base = y - ry + (2 * ry) * lid
        bulge = ry * 0.22 * (1.0 - lid)  # the edge sags in the middle, flatter when closing
        upper, lower = [], []
        steps = 40
        for i in range(steps + 1):
            # Sample by angle: dense near the eye corners, so the outline stays round.
            k = -math.cos(math.pi * i / steps)
            dx = rx * k
            half = ry * math.sqrt(max(0.0, 1.0 - k * k))
            top, bottom = y - half, y + half
            edge = base + bulge * (1.0 - k * k) + slope * ry * 0.45 * k * inner
            clipped = edge >= bottom - 1
            edge = min(edge, bottom)
            if edge > top:
                upper.append((x + dx, top))
                lower.append((x + dx, edge, clipped))
        if len(upper) < 2:
            return
        self._poly(self.canvas, upper + [(px, py) for px, py, _ in lower[::-1]], (111, 119, 123))
        # The dark edge only where the lid ends inside the eye (not along the eye rim).
        edge_line = [(int(px), int(py)) for px, py, clipped in lower if not clipped]
        if len(edge_line) >= 2:
            pygame.draw.lines(self.canvas, (18, 24, 27), False, edge_line, 6)

    def _draw_brow(self, center, style="normal", mirror=False):
        x, y = center
        if style == "angry":
            pts = [(x - 83, y - 4), (x - 50, y - 18), (x + 45, y + 10), (x + 82, y + 23), (x + 45, y + 24), (x - 42, y + 5)]
        elif style == "furious":
            pts = [(x - 84, y - 2), (x - 50, y - 14), (x + 44, y + 34), (x + 80, y + 54), (x + 40, y + 50), (x - 44, y + 8)]
        elif style == "arched":
            pts = [(x - 78, y - 6), (x - 45, y - 30), (x + 42, y - 36), (x + 78, y - 18), (x + 40, y - 25), (x - 45, y - 19)]
        elif style == "sad":
            pts = [(x - 80, y + 14), (x - 42, y - 5), (x + 40, y - 15), (x + 80, y - 7), (x + 40, y - 1), (x - 42, y + 10)]
        elif style == "raised":
            pts = [(x - 78, y + 10), (x - 45, y - 12), (x + 42, y - 18), (x + 78, y - 2), (x + 40, y - 7), (x - 45, y - 1)]
        elif style == "flat":
            pts = [(x - 76, y), (x - 42, y - 7), (x + 42, y - 7), (x + 76, y), (x + 42, y + 3), (x - 42, y + 3)]
        else:
            pts = [(x - 78, y + 8), (x - 44, y - 8), (x + 44, y - 8), (x + 78, y + 8), (x + 42, y + 1), (x - 42, y + 1)]
        if mirror:
            pts = [(2 * x - px, py) for px, py in pts]
        self._poly(self.canvas, pts, (27, 35, 39))
        pygame.draw.lines(self.canvas, (0, 177, 190), False, pts[:4], 3)

    def _draw_antennas(self, now: float):
        """Two springy curved antennas with glowing tips; their pose follows the emotion."""
        state = self.emotion
        length, lean, droop, sway, speed = 118.0, 0.32, 0.0, 7.0, 1.6
        tip = (40, 232, 242)
        glow = 0.0
        if state in ("sad", "tired"):
            droop, lean, sway, speed = 0.95 if state == "tired" else 0.7, 0.55, 3.0, 0.8
        elif state == "surprised":
            length, lean, sway = 140.0, 0.12, 2.5
        elif state in ("happy", "laugh"):
            sway, speed = 12.0, 4.5
        elif state == "angry":
            sway, speed, tip = 4.0, 23.0, ANGER_RED
        elif state == "irritated":
            sway, speed = 3.0, 14.0
        elif state == "sarcastic":
            lean = 0.45
        elif state == "listening":
            glow = self.listening_level
        elif state == "speaking":
            glow = 0.25 + 0.75 * self.mouth_level
        elif state == "processing":
            glow = 0.5 + 0.5 * math.sin(now * 6.0)

        for side, base_x, phase in ((-1, 585, 0.0), (1, 695, 1.9)):
            base_y = 184
            wobble = math.sin(now * speed + phase)
            pts = []
            steps = 14
            for i in range(steps + 1):
                s = i / steps
                bend = math.sin(s * math.pi * 1.8 + phase) * 16 * s  # the funny kink
                x = base_x + side * (lean * length * s + bend) + wobble * sway * s * s
                y = base_y - length * s + droop * length * s * s * 1.15
                pts.append((x, y))
            ipts = [(int(x), int(y)) for x, y in pts]
            pygame.draw.lines(self.canvas, (16, 22, 25), False, ipts, 13)
            pygame.draw.lines(self.canvas, (150, 157, 161), False, ipts, 7)
            pygame.draw.lines(self.canvas, (205, 210, 212), False, [(x - 1, y) for x, y in ipts[:-2]], 2)
            # socket on the head
            pygame.draw.rect(self.canvas, (16, 22, 25), (base_x - 15, base_y - 8, 30, 16), border_radius=4)
            pygame.draw.rect(self.canvas, (120, 127, 131), (base_x - 10, base_y - 5, 20, 8), border_radius=3)
            # glowing tip
            tx, ty = ipts[-1]
            r = 15 + int(4 * glow)
            self._aa_circle(self.canvas, (tx, ty), r + 6, (5, 9, 10))
            c = tuple(min(255, int(v * (0.75 + 0.25 * glow) + 50 * glow)) for v in tip)
            self._aa_circle(self.canvas, (tx, ty), r, c)
            self._aa_circle(self.canvas, (tx - r // 3, ty - r // 3), max(3, r // 3), (225, 255, 255))

    def _draw_teeth(self, cx, cy, w, h, gap, tilt=0.0):
        """Grille mouth: a dark plate with an upper and a lower row of teeth; gap opens it."""
        pad = 6
        sw, sh = w + 2 * pad, h + gap + 2 * pad
        surf = pygame.Surface((sw, sh), pygame.SRCALPHA)
        plate = pygame.Rect(0, 0, sw, sh)
        pygame.draw.rect(surf, (12, 19, 21), plate, border_radius=12)
        row_h = max(6, h // 2)
        n = max(4, w // 22)
        tooth_w = w / n
        for row_y in (pad, pad + row_h + gap):
            row = pygame.Rect(pad, row_y, w, row_h)
            pygame.draw.rect(surf, (214, 222, 224), row, border_radius=5)
            for i in range(1, n):
                x = int(pad + i * tooth_w)
                pygame.draw.line(surf, (70, 80, 84), (x, row_y + 2), (x, row_y + row_h - 3), 3)
        pygame.draw.rect(surf, (0, 180, 193), plate, 4, border_radius=12)
        if tilt:
            surf = pygame.transform.rotate(surf, tilt)
        self.canvas.blit(surf, (cx - surf.get_width() // 2, cy - surf.get_height() // 2))

    def _draw_mouth(self, now: float):
        x, y = 640, 526
        state = self.emotion
        level = self.mouth_level
        if state == "processing":
            # Three animated processing bars instead of a mouth.
            phase = int(now * 5) % 4
            for i in range(3):
                c = CYAN if i == phase % 3 else (0, 95, 105)
                pygame.draw.rect(self.canvas, c, (602 + i * 38, 516, 22, 8), border_radius=3)
            return
        if state == "speaking":
            level = max(level, 0.12 + 0.32 * (0.5 + 0.5 * math.sin(now * 15.0)))
        # (width, teeth height, opening 0..1, tilt deg, x shift)
        shape = {
            "speaking": (128, 30, level, 0, 0),
            "laugh": (158, 32, 0.85, 0, 0),
            "happy": (150, 30, 0.18, 0, 0),
            "wink": (146, 30, 0.12, 4, 6),
            "surprised": (92, 28, 0.9, 0, 0),
            "angry": (164, 40, 0.0, 0, 0),
            "irritated": (124, 28, 0.0, -3, 0),
            "sarcastic": (126, 28, 0.06, 9, 26),
            "sad": (104, 26, 0.0, 0, 0),
            "tired": (96, 24, 0.1, -4, 0),
            "doubt": (112, 26, 0.0, -7, -8),
        }.get(state, (120, 28, 0.0, 0, 0))
        w, h, opening, tilt, shift = shape
        self._draw_teeth(x + shift, y, w, h, int(34 * min(1.0, opening)), tilt)

    def _draw_sound_waves(self, now: float):
        if self.emotion not in ("listening", "speaking"):
            return
        level = self.listening_level if self.emotion == "listening" else 0.45
        pulse = 0.5 + 0.5 * math.sin(now * 8.0)
        for side in (-1, 1):
            for i in range(3):
                height = 24 + i * 15 + int(18 * pulse * level)
                x = 245 if side < 0 else 1035
                x += side * i * 13
                y = 405
                rect = pygame.Rect(x - 4, y - height, 8, height * 2)
                pygame.draw.arc(self.canvas, (0, 170 + i * 18, 185 + i * 18), rect,
                                -math.pi / 2, math.pi / 2, 4) if side < 0 else pygame.draw.arc(
                                    self.canvas, (0, 170 + i * 18, 185 + i * 18), rect,
                                    math.pi / 2, 3 * math.pi / 2, 4)

    def _draw_attention_marks(self, now: float):
        if self.emotion == "surprised":
            for x, direction in ((900, 1), (380, -1)):
                pygame.draw.line(self.canvas, CYAN, (x, 275), (x + direction * 18, 245), 7)
                pygame.draw.line(self.canvas, CYAN, (x + 22, 286), (x + direction * 35, 270), 6)
        elif self.emotion == "angry":
            cx, cy, r = 940, 232, 19
            for dx, dy, start in ((-1, -1, -0.5 * math.pi), (1, -1, math.pi),
                                  (1, 1, 0.5 * math.pi), (-1, 1, 0.0)):
                rect = pygame.Rect(cx + dx * r - r, cy + dy * r - r, 2 * r, 2 * r)
                pygame.draw.arc(self.canvas, ANGER_RED, rect, start, start + 0.5 * math.pi, 7)
        elif self.emotion == "tired":
            for i in range(3):
                txt = self.font.render("z", True, CYAN)
                self.canvas.blit(txt, (930 + i * 22, 270 - i * 18))

    def _draw_face_features(self, now: float):
        state = self.emotion
        blink = self._blink_amount(now)
        left = (475, 355)
        right = (805, 355)
        po = self.pupil_offset
        left_offset = [po[0], po[1]]
        right_offset = [po[0], po[1]]
        left_scale = right_scale = 1.0
        left_lid = right_lid = blink
        lid_slope = 0.0
        left_closed = right_closed = False
        left_wink = right_wink = False
        brow_l = brow_r = "normal"

        if state == "happy":
            left_lid = right_lid = 0.46
            brow_l = brow_r = "raised"
        elif state == "surprised":
            left_scale = right_scale = 1.13
            left_lid = right_lid = 0.0
            brow_l = brow_r = "raised"
        elif state == "thinking":
            left_offset = [-10, -18]
            right_offset = [8, -23]
            brow_l, brow_r = "flat", "raised"
            left_lid, right_lid = 0.18, 0.10
        elif state == "curious":
            left_offset = [18, -4]
            right_offset = [18, -4]
            brow_l, brow_r = "raised", "normal"
        elif state == "doubt":
            left_offset = [17, 4]
            right_offset = [-12, -2]
            left_lid, right_lid = 0.24, 0.0
            brow_l, brow_r = "raised", "flat"
        elif state == "serious":
            left_lid = right_lid = 0.28
            brow_l = brow_r = "flat"
        elif state == "irritated":
            left_lid = right_lid = 0.40
            brow_l = brow_r = "angry"
            lid_slope = 0.55
            left_offset = [0, 7]
            right_offset = [0, 7]
        elif state == "sad":
            left_lid = right_lid = 0.20
            brow_l = brow_r = "sad"
            lid_slope = -0.45
            left_offset = [0, 13]
            right_offset = [0, 13]
        elif state == "tired":
            left_lid = right_lid = 0.78
            brow_l = brow_r = "flat"
            lid_slope = -0.25
            left_offset = [0, 13]
            right_offset = [0, 13]
        elif state == "angry":
            left_lid = right_lid = 0.42
            lid_slope = 0.95
            brow_l = brow_r = "furious"
            left_offset = [6, 9]
            right_offset = [-6, 9]
        elif state == "sarcastic":
            # Asymmetric "oh really": one half-closed unimpressed eye, the other brow up, side-eye.
            left_lid, right_lid = 0.52, 0.12
            brow_l, brow_r = "flat", "arched"
            left_offset = [-15, 3]
            right_offset = [-15, 3]
        elif state == "wink":
            left_wink = True
            brow_l, brow_r = "raised", "normal"
        elif state == "laugh":
            left_closed = right_closed = True
            brow_l = brow_r = "raised"
        elif state == "listening":
            left_scale = right_scale = 1.04
            left_lid = right_lid = 0.03
            brow_l = brow_r = "raised"
        elif state == "speaking":
            left_lid = right_lid = 0.08
        elif state == "processing":
            left_lid = right_lid = 0.34
            left_offset = [0, -17]
            right_offset = [0, -17]
            brow_l, brow_r = "flat", "flat"

        # Blink is additive but never overrides deliberately closed eyes.
        if state not in ("laugh", "wink", "tired"):
            left_lid = min(0.92, left_lid + blink)
            right_lid = min(0.92, right_lid + blink)

        self._draw_brow((475, 260), brow_l)
        self._draw_brow((805, 260), brow_r, mirror=True)
        self._draw_eye(left, left_offset, left_scale, left_lid, lid_slope,
                       closed=left_closed, wink=left_wink)
        self._draw_eye(right, right_offset, right_scale, right_lid, lid_slope,
                       closed=right_closed, wink=right_wink)
        self._draw_mouth(now)

    def draw(self, dt: float = 1 / 30) -> pygame.Surface:
        now = time.monotonic()
        self._update_idle_motion(now, dt)
        self.canvas.blit(self.base, (0, 0))
        self._draw_antennas(now)
        self._draw_face_features(now)
        self._draw_sound_waves(now)
        self._draw_attention_marks(now)

        # Scale to the physical display while preserving the 16:9 composition.
        sw, sh = self.screen.get_size()
        scale = min(sw / LOGICAL_SIZE[0], sh / LOGICAL_SIZE[1])
        out_size = (max(1, int(LOGICAL_SIZE[0] * scale)), max(1, int(LOGICAL_SIZE[1] * scale)))
        frame = pygame.transform.smoothscale(self.canvas, out_size)
        self.screen.fill((0, 0, 0))
        self.screen.blit(frame, ((sw - out_size[0]) // 2, (sh - out_size[1]) // 2))
        return self.screen
