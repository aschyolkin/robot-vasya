"""Позы Васи E. Время в секундах на монотонной шкале клиента, без зависимости от FPS."""

from __future__ import annotations

from dataclasses import astuple, dataclass, replace
from math import exp, pi, sin

from core.states import AssistantState as State

from .adapter import EMOTION_MAP, FaceSnapshot, resolve_face_emotion


def ramp(t: float, start: float, end: float) -> float:
    u = min(1.0, max(0.0, (t - start) / (end - start)))
    return u * u * (3 - 2 * u)


def hold(t: float, a: float, b: float, c: float, d: float) -> float:
    return ramp(t, a, b) - ramp(t, c, d)


@dataclass(frozen=True)
class Expression:
    listen: float = 0.0
    think: float = 0.0
    snark: float = 0.0
    laugh: float = 0.0
    grin: float = 0.0
    anger: float = 0.0
    sleep: float = 0.0
    sad: float = 0.0
    wide: float = 0.0
    tired: float = 0.0
    tilt: float = 0.0
    yaw: float = 0.0

    def blend(self, other: Expression, u: float) -> Expression:
        if u >= 1:
            return other
        if u <= 0:
            return self
        return Expression(*(a + (b - a) * u for a, b in zip(astuple(self), astuple(other))))


# Несколько компонентов на эмоцию. Отдельный жест можно отменить без смены выражения.
POSES = {
    "neutral": Expression(),
    "happy": Expression(grin=0.75, wide=0.33, tilt=4),
    "laugh": Expression(laugh=1, grin=1),
    "sarcastic": Expression(snark=1, grin=1, yaw=0.44),
    "smug": Expression(snark=0.65, grin=0.53, tired=0.3, tilt=3),
    "thinking": Expression(think=1, yaw=-0.55),
    "curious": Expression(listen=0.56, wide=0.32, tilt=-3, yaw=0.3),
    "surprised": Expression(wide=1, tilt=5),
    "confused": Expression(think=0.65, snark=0.48, tilt=5, yaw=0.58),
    "insight": Expression(wide=0.72, grin=0.58, tilt=-6),
    "angry": Expression(anger=1, yaw=-0.2),
    "irritated": Expression(anger=0.66, tired=0.24, tilt=6),
    "disgust": Expression(anger=0.53, think=0.29, tilt=-5, tired=0.24),
    "sad": Expression(sad=1, tilt=7),
    "disappointed": Expression(sad=0.68, tired=0.56, tilt=-5),
    "tired": Expression(tired=0.85, sad=0.25, tilt=6),
    "bored": Expression(tired=0.66, snark=0.39, tilt=-4),
    "sleep": Expression(sleep=1, tired=0.55, tilt=8),
    "alert": Expression(wide=0.77, listen=0.23, tilt=-4),
    "error": Expression(anger=0.48, wide=0.72, tilt=-8),
    "listening": Expression(listen=1, yaw=-0.54),
    "processing": Expression(think=1, yaw=-0.48),
    "connecting": Expression(think=0.57, wide=0.29),
    "mute": Expression(tired=0.31, tilt=-3),
    "interrupted": Expression(wide=0.92, anger=0.15),
}
AUTO = {
    "listening": "listen",
    "thinking": "chin",
    "processing": "chin",
    "confused": "chin",
    "angry": "cross",
    "irritated": "cross",
    "sarcastic": "shrug",
    "smug": "shrug",
    "insight": "nod",
    "happy": "nod",
    "alert": "nod",
    "curious": "listen",
}


@dataclass(frozen=True)
class Mouth:
    width: float
    gap: float
    curve: float
    teeth: float

    def blend(self, other: Mouth, u: float) -> Mouth:
        return Mouth(*(a + (b - a) * u for a, b in zip(astuple(self), astuple(other))))


# Ширина, раскрытие, изгиб, видимая доля зубов. Это визуальная оценка по PCM.
SHAPES = {
    "closed": Mouth(118, 1, 6, 0),
    "narrow": Mouth(65, 20, 3, 0.19),
    "round": Mouth(53, 48, -10, 0.06),
    "oval": Mouth(81, 59, -12, 0.18),
    "open": Mouth(121, 71, -14, 0.27),
    "wide": Mouth(146, 53, -4, 0.34),
    "smile": Mouth(153, 37, 7, 0.42),
    "teeth": Mouth(129, 22, 3, 0.91),
    "hiss": Mouth(82, 14, 0, 0.74),
}


@dataclass(frozen=True)
class Pose:
    expression: Expression
    phase: float
    gaze: tuple[float, float]
    blink: float
    nod: float
    beat: float
    opening: float
    gesture: str = "none"
    lift: float = 0.0
    cross: float = 0.0
    cross2: float = 0.0
    mouth: Mouth | None = None
    spring: float = 0.0
    gleam: float = 0.0
    light: str = "red"
    pulse: float = 0.0
    lid_lift: float = 0.0


class Motion:
    """Один переход лица, один жест с возвратом руки, независимая артикуляция."""

    def __init__(self, *, calm: bool = False, gestures: bool = True) -> None:
        self.calm = calm
        self.gestures = gestures
        self._origin = self._last_sample = None
        self._last_seen = -float("inf")
        self._attention = self._look_x = self._look_y = 0.0
        self._key = None
        self._start = self._blink = self._hand_start = -100.0
        self._from = self._to = POSES["neutral"]
        self._hand = "none"
        self._last_gesture = "none"
        self._queued = None
        self._strength = 1.0
        self._hand_end = self._hand_return = -100.0
        self._lips = self._prev_lips = SHAPES["closed"]
        self._lips_since = -100.0

    def _expression(self, now):
        return self._from.blend(self._to, ramp(now, self._start, self._start + 0.30))

    def _start_gesture(self, hand, now, strength):
        if self._hand == hand and now < self._hand_end and strength > 0:
            return
        # При смене формы кисти сначала уводим старую за край кадра.
        if self._hand != "none" and now < self._hand_end:
            self._hand_return = self._lift(now)
            self._hand_end = now
        if hand == "none" or not self.gestures or strength <= 0:
            self._queued = None
            return
        if hand == self._last_gesture and now - self._hand_start < 2.5:
            self._queued = None
            return
        self._queued = (hand, strength, max(now, self._hand_end + 0.28))

    def _lift(self, now):
        if now >= self._hand_end:
            return self._hand_return * (1 - ramp(now, self._hand_end, self._hand_end + 0.28))
        return ramp(now, self._hand_start, self._hand_start + 0.43)

    def _articulate(self, snap, now):
        if snap.state is not State.SPEAKING:
            self._lips = self._prev_lips = SHAPES["closed"]
            self._lips_since = -100.0
            return None
        level = snap.mouth_level
        base = SHAPES.get(snap.viseme, SHAPES["open"])
        wanted = (
            SHAPES["closed"]
            if level <= 0.015 or snap.viseme == "closed"
            else Mouth(base.width, base.gap * (0.32 + 0.68 * level), base.curve, base.teeth)
        )
        shape = self._prev_lips.blend(self._lips, ramp(now, self._lips_since, self._lips_since + 0.05))
        if self._lips != wanted:
            self._prev_lips, self._lips, self._lips_since = shape, wanted, now
        # На первом кадре уже видна атака звука. Тишина сразу закрывает рот.
        if wanted == SHAPES["closed"]:
            self._prev_lips = wanted
            return wanted
        return shape.blend(wanted, 0.65)

    def _track(self, now: float, target: tuple[float, float] | None) -> None:
        if target is None and not self._attention:
            return
        dt = max(0, now - self._last_sample) if self._last_sample is not None else 0
        # Зеркалим только горизонталь. При потере лица плавно возвращаем обычную мимику.
        if target is not None:
            self._last_seen = now
            x, y = 1 - 2 * target[0], 2 * target[1] - 1
        else:
            x = y = 0.0
        u = 1 - exp(-dt / (0.16 if target is not None else 0.3))
        self._attention += (float(target is not None) - self._attention) * u
        self._look_x += (x - self._look_x) * u
        self._look_y += (y - self._look_y) * u
        if target is None and self._attention < 0.001:
            self._attention = self._look_x = self._look_y = 0.0

    def sample(self, snap: FaceSnapshot, now: float, *,
               target: tuple[float, float] | None = None) -> Pose:
        if self._origin is None:
            self._origin = now
        self._track(now, target)
        t = now - self._origin
        cue = snap.direction if snap.state is State.SPEAKING else None
        change = snap.state_since
        if snap.state in (State.IDLE, State.SPEAKING):
            change = max(change, cue.since if cue else snap.emotion_since)
        name = resolve_face_emotion(snap, now)
        if snap.state is State.SPEAKING:
            name = cue.emotion if cue else EMOTION_MAP.get(snap.emotion, "neutral")
        elif snap.state is State.CONNECTING:
            name = "connecting"
        elif (
            snap.state is State.IDLE
            and snap.interrupted_at is not None
            and now - snap.interrupted_at < 0.52
        ):
            name = "interrupted"
            change = snap.interrupted_at
        elif snap.state is State.IDLE and name == "neutral":
            change = max(change, self._last_seen)
            idle = now - change
            if idle >= 90:
                name = "sleep"
                change += 90
            elif idle >= 32:
                name = "bored"
                change += 32
        if snap.muted and snap.state not in (State.ERROR, State.OFFLINE, State.SPEAKING):
            name = "mute"
        power = cue.intensity if cue else 1.0
        key = (snap.state, snap.state_since, name, cue, snap.muted)
        if key != self._key:
            # При пропуске кадров начинаем с момента события, а не с первого показа.
            if self._last_sample is None or self._key[-1] != snap.muted:
                change = now
            else:
                change = min(now, max(self._last_sample, change))
            self._from = self._expression(change)
            self._to = POSES["neutral"].blend(POSES[name], power)
            self._start, self._key = change, key
            gesture = cue.gesture if cue else "auto"
            if gesture == "auto":
                gesture = AUTO.get(name, "none")
            if snap.muted or (snap.state is State.IDLE and snap.emotion_since < snap.state_since):
                gesture = "none"
            self._start_gesture(gesture, change, power)
        self._last_sample = now
        if self._queued and now >= self._queued[2]:
            self._hand, self._strength, self._hand_start = self._queued
            self._last_gesture = self._hand
            self._hand_end = self._hand_start + (2.3 if self._hand == "cross" else 1.65)
            self._hand_return = 1.0
            self._queued = None
        elapsed = now - self._start
        e = self._expression(now)
        if self._attention:
            e = replace(e, yaw=e.yaw * (1 - self._attention) + 0.68 * self._look_x,
                        tilt=e.tilt - 4 * self._look_x)
        if snap.blink:
            self._blink = now
        blink = hold(now - self._blink, 0, 0.065, 0.09, 0.21)
        phase = 2 * pi * t / 12
        auto = 0.0 if self.calm else 1.0
        for at in (2.76, 5.08, 7.86, 10.97):
            blink = max(blink, auto * hold(t % 12, at - 0.07, at, at + 0.035, at + 0.15))
        beat = auto * sin(2 * pi * elapsed * 3.05)
        laugh = e.laugh
        blink = max(blink, e.sleep, laugh * (1 if elapsed < 1.25 else 0.53))
        opening = laugh * (0.72 + 0.27 * beat) + 0.36 * e.wide + 0.14 * e.sad
        mouth = self._articulate(snap, now)
        if mouth:
            opening = mouth.gap / 75
        drift = auto * (hold(t % 12, 2.7, 2.83, 3.72, 3.85) * 12 - hold(t % 12, 7.8, 7.92, 9, 9.15) * 16)
        gaze = (
            3 + drift - 16 * e.listen + 12 * e.think - 9 * e.anger + auto * 1.6 * sin(phase * 7),
            -8 * e.listen - 21 * e.think + 6 * e.sad + 4 * e.snark + auto * 2 * sin(phase * 3),
        )
        if self._attention:
            gaze = (gaze[0] * (1 - self._attention) + 22 * self._look_x,
                    gaze[1] * (1 - self._attention) + 16 * self._look_y)
        lift = self._lift(now)
        hand = self._hand if lift else "none"
        nod = auto * 14 * hold(elapsed, 0, 0.10, 0.12, 0.33)
        nod += 12 * self._look_y
        if hand == "nod":
            nod += 23 * self._strength * hold(now - self._hand_start, 0.25, 0.41, 0.48, 0.73)
        spring = auto * 10 * exp(-4 * elapsed) * sin(20 * elapsed)
        light = {
            State.SPEAKING: "blue",
            State.THINKING: "amber",
            State.LISTENING: "green",
            State.CONNECTING: "amber",
            State.OFFLINE: "off",
            State.ERROR: "error",
        }.get(snap.state, "red")
        if e.sleep > 0.5 or snap.muted:
            light = "off"
        if name == "error":
            light = "error"
        level = snap.mouth_level if snap.state in (State.SPEAKING, State.LISTENING) else 0.25
        return Pose(
            e,
            phase * auto,
            gaze,
            blink,
            nod,
            beat,
            opening,
            hand,
            lift if hand in ("listen", "chin", "shrug") else 0.0,
            lift if hand == "cross" else 0.0,
            self._lift(now - 0.08) if hand == "cross" else 0.0,
            mouth,
            spring,
            auto * e.grin * hold(elapsed, 0.38, 0.5, 0.54, 0.73),
            light,
            level,
            lid_lift=max(0.0, -16 * self._look_y),
        )
