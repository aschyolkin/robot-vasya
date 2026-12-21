"""FaceAdapter — единственная точка управления лицом для бизнес-логики.

Методы адаптера потокобезопасны и не трогают pygame. Главный поток (FaceRunner)
забирает снимок раз в кадр.

* Состояние, эмоция, рот — «последнее значение» (coalesce): устаревшие команды
  заменяются новыми, память постоянна.
* Субтитры — ограниченная очередь (ТЗ: порядок caption должен сохраняться): каждый
  держится на экране не меньше MIN_CAPTION_S, при переполнении теряются самые старые
  из ещё не показанных.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable

from core.states import AssistantState

log = logging.getLogger(__name__)

# Эмоции протокола (ТЗ + наши расширения) -> имена выражений face.robot.FACES (20 эмоций по матрице-референсу).
EMOTION_MAP: dict[str, str] = {name: name for name in (
    "neutral",
    "happy",
    "laugh",
    "sarcastic",
    "smug",
    "thinking",
    "curious",
    "surprised",
    "confused",
    "insight",
    "angry",
    "irritated",
    "disgust",
    "sad",
    "disappointed",
    "tired",
    "bored",
    "sleep",
    "alert",
    "error",
)}
EMOTIONS: tuple[str, ...] = tuple(EMOTION_MAP)
EMOTION_MAP["doubt"] = "confused"  # старое имя, принимаем для совместимости

# Состояния, которые важнее эмоции, -> выражение лица.
STATE_FACE: dict[AssistantState, str] = {
    AssistantState.LISTENING: "listening",
    AssistantState.THINKING: "processing",
    AssistantState.SPEAKING: "speaking",
    AssistantState.ERROR: "error",
    AssistantState.STOPPING: "tired",
    AssistantState.CONNECTING: "processing",
    AssistantState.OFFLINE: "sleep",
}

# Служебные субтитры состояний связи: перекрывают обычные, пока состояние активно.
STATUS_CAPTION: dict[AssistantState, str] = {
    AssistantState.CONNECTING: "Подключаюсь к серверу…",
    AssistantState.OFFLINE: "Нет связи с сервером",
}

EMOTION_HOLD_S = 8.0  # сколько эмоция ответа держится в IDLE
ERROR_HOLD_S = 2.0  # сколько выражение ошибки держится на экране

MAX_CAPTION_CHARS = 300
MIN_CAPTION_S = 1.2  # минимальное время показа субтитра, если за ним есть следующий
CAPTION_QUEUE = 8  # сколько субтитров может ждать показа


@dataclass(frozen=True)
class DirectionCue:
    sentence_id: int
    emotion: str
    gesture: str
    intensity: float
    since: float


@dataclass(frozen=True)
class FaceSnapshot:
    state: AssistantState
    state_since: float
    emotion: str  # имя из EMOTIONS (ТЗ)
    emotion_since: float
    caption: str | None
    mouth_level: float
    blink: bool
    closed: bool
    brightness: int = 100  # 0..100 — программное затемнение кадра (подсветки у HDMI-монитора нет)
    viseme: str | None = None
    direction: DirectionCue | None = None
    muted: bool = False
    interrupted_at: float | None = None


def normalize_emotion(emotion: str | None) -> str:
    name = (emotion or "").strip().lower()
    if name not in EMOTION_MAP:
        log.warning("Неизвестная эмоция %r, используется neutral", emotion)
        return "neutral"
    return name


def clamp_level(level: float) -> float:
    try:
        value = float(level)
    except (TypeError, ValueError):
        return 0.0
    if math.isnan(value):
        return 0.0
    return max(0.0, min(1.0, value))


def resolve_caption(snap: FaceSnapshot) -> str | None:
    """Текст на экране: служебный для CONNECTING/OFFLINE, иначе текущий субтитр."""
    return STATUS_CAPTION.get(snap.state, snap.caption)


def resolve_face_emotion(snap: FaceSnapshot, now: float,
                         emotion_hold: float = EMOTION_HOLD_S,
                         error_hold: float = ERROR_HOLD_S) -> str:
    """Итоговое имя выражения для рендерера. Состояние главнее эмоции."""
    if snap.state is AssistantState.ERROR:
        return STATE_FACE[snap.state] if now - snap.state_since < error_hold else "neutral"
    if snap.state in STATE_FACE:
        return STATE_FACE[snap.state]
    # IDLE: эмоция последнего ответа, затем нейтральное лицо.
    if snap.emotion != "neutral" and now - snap.emotion_since < emotion_hold:
        return EMOTION_MAP[snap.emotion]
    return "neutral"


class FaceAdapter:
    def __init__(self, clock: Callable[[], float] = time.monotonic, *,
                 animation_enabled: bool = False, visemes_enabled: bool = False) -> None:
        self.animation_enabled = animation_enabled
        self.visemes_enabled = visemes_enabled
        self._viseme: str | None = None
        self._direction: DirectionCue | None = None
        self._last_sentence = 0
        self._muted = False
        self._interrupted_at: float | None = None
        self._clock = clock
        self._lock = threading.Lock()
        now = clock()
        self._state = AssistantState.IDLE
        self._state_since = now
        self._emotion = "neutral"
        self._emotion_since = now
        self._caption: str | None = None
        self._caption_since = now
        self._pending: deque[str | None] = deque()
        self._mouth = 0.0
        self._blink = False
        self._closed = False
        self._brightness = 100

    def set_state(self, state: AssistantState | str) -> None:
        parsed = AssistantState.parse(state)
        with self._lock:
            if parsed is not self._state:
                self._state = parsed
                self._state_since = self._clock()
                self._mouth = 0.0
                self._viseme = None
                self._direction = None
                self._interrupted_at = None
                if parsed in (AssistantState.OFFLINE, AssistantState.CONNECTING):
                    self._last_sentence = 0
                    self._emotion = "neutral"

    def interrupt(self) -> None:
        with self._lock:
            self._direction = None
            self._viseme = None
            self._mouth = 0.0
            self._emotion = "neutral"
            self._interrupted_at = self._clock()

    def set_muted(self, muted: bool) -> None:
        with self._lock:
            self._muted = muted
            self._direction = None
            if muted:
                self._mouth = 0.0
                self._viseme = None

    def set_direction(self, direction: object) -> None:
        """Принимаем только следующую подсказку текущей сессии во время речи."""
        if not self.animation_enabled:
            return
        from protocol.animation import validate_direction

        data = validate_direction(direction)
        with self._lock:
            if self._state is not AssistantState.SPEAKING or self._muted:
                return
            if data is None:
                self._direction = None
            elif data["id"] > self._last_sentence:
                self._last_sentence = data["id"]
                self._direction = DirectionCue(data["id"], data["emotion"], data["gesture"],
                                               data["intensity"], self._clock())

    def set_articulation(self, level: float, viseme: str | None) -> None:
        with self._lock:
            if self._state is AssistantState.SPEAKING:
                self._mouth = clamp_level(level)
                self._viseme = viseme if self.visemes_enabled else None

    def set_emotion(self, emotion: str) -> None:
        name = normalize_emotion(emotion)
        with self._lock:
            self._emotion = name
            self._emotion_since = self._clock()

    def set_caption(self, text: str | None) -> None:
        """Поставить субтитр в очередь (None — убрать после текущего)."""
        if text is not None:
            text = " ".join(str(text).split())[:MAX_CAPTION_CHARS] or None
        with self._lock:
            if len(self._pending) >= CAPTION_QUEUE:
                dropped = self._pending.popleft()
                log.debug("Очередь субтитров полна, пропущен %r", dropped)
            self._pending.append(text)
            self._advance_caption(self._clock())

    def clear_caption(self, flush: bool = False) -> None:
        """Убрать субтитр по очереди; flush=True — сразу, выбросив ожидающие (abort, обрыв)."""
        if not flush:
            self.set_caption(None)
            return
        with self._lock:
            self._pending.clear()
            self._caption = None
            self._caption_since = self._clock()

    def _advance_caption(self, now: float) -> None:
        # под self._lock
        while self._pending and (self._caption is None
                                 or now - self._caption_since >= MIN_CAPTION_S):
            self._caption = self._pending.popleft()
            self._caption_since = now

    def set_mouth_level(self, level: float) -> None:
        value = clamp_level(level)
        with self._lock:
            self._mouth = value
            self._viseme = None

    def set_brightness(self, percent: int) -> None:
        with self._lock:
            self._brightness = max(0, min(100, int(percent)))

    def blink(self) -> None:
        with self._lock:
            self._blink = True

    def close(self) -> None:
        with self._lock:
            self._closed = True

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    def snapshot(self) -> FaceSnapshot:
        """Снимок для главного потока; запрос моргания при этом потребляется."""
        with self._lock:
            self._advance_caption(self._clock())
            snap = FaceSnapshot(self._state, self._state_since, self._emotion,
                                self._emotion_since, self._caption, self._mouth,
                                self._blink, self._closed, self._brightness,
                                self._viseme, self._direction, self._muted, self._interrupted_at)
            self._blink = False
            return snap
