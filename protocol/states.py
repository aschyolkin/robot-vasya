"""Состояния ассистента и переходы (ТЗ protocol §9, upstream device_state + application.cc).

Чистая логика без ввода-вывода: transition() считает новое состояние, event_for() переводит
сообщение протокола в событие. Используют клиент (лицо, аудио) и тесты/симулятор.
"""

from __future__ import annotations

from enum import Enum

from .messages import (Abort, Direction, Listen, ListenMode, ListenState, Message, ServerHello,
                       Tts, TtsState)


class AssistantState(str, Enum):
    IDLE = "IDLE"
    LISTENING = "LISTENING"
    THINKING = "THINKING"      # локальное: после listen stop до tts start (в upstream его нет)
    SPEAKING = "SPEAKING"
    ERROR = "ERROR"
    STOPPING = "STOPPING"      # завершение программы
    CONNECTING = "CONNECTING"  # WebSocket открывается, ждём server hello
    OFFLINE = "OFFLINE"        # нет связи с сервером

    @classmethod
    def parse(cls, value: "AssistantState | str") -> "AssistantState":
        if isinstance(value, cls):
            return value
        return cls(str(value).strip().upper())


class Event(str, Enum):
    CONNECT = "connect"            # клиент начал подключение
    CONNECTED = "connected"        # получен корректный server hello
    DISCONNECTED = "disconnected"  # обрыв, таймаут hello или 120 с тишины
    LISTEN_START = "listen_start"
    LISTEN_STOP = "listen_stop"
    TTS_START = "tts_start"
    TTS_STOP = "tts_stop"
    ABORT = "abort"
    ERROR = "error"                # локальная ошибка (таймаут ответа, сбой аудио)
    RECOVER = "recover"            # выход из ERROR
    SHUTDOWN = "shutdown"


class InvalidTransition(ValueError):
    def __init__(self, state: AssistantState, event: Event) -> None:
        super().__init__(f"событие {event.value} недопустимо в состоянии {state.value}")
        self.state = state
        self.event = event


S = AssistantState
_ACTIVE = frozenset({S.LISTENING, S.THINKING, S.SPEAKING})

# (событие) -> {из состояния: в состояние}. Чего нет в таблице и нет в _NOOP — InvalidTransition.
_TABLE: dict[Event, dict[AssistantState, AssistantState]] = {
    Event.CONNECT: {S.IDLE: S.CONNECTING, S.OFFLINE: S.CONNECTING, S.ERROR: S.CONNECTING},
    Event.CONNECTED: {S.CONNECTING: S.IDLE},
    Event.LISTEN_START: {S.IDLE: S.LISTENING},
    Event.LISTEN_STOP: {S.LISTENING: S.THINKING},
    Event.TTS_START: {S.IDLE: S.SPEAKING, S.LISTENING: S.SPEAKING, S.THINKING: S.SPEAKING,
                      S.SPEAKING: S.SPEAKING},
    Event.ABORT: {s: S.IDLE for s in _ACTIVE},
    Event.RECOVER: {S.ERROR: S.IDLE},
}

# Безопасно игнорируются (гонки сети): tts stop / abort после abort, повторный обрыв и т.п.
_NOOP: dict[Event, frozenset[AssistantState]] = {
    Event.TTS_STOP: frozenset(set(S) - {S.SPEAKING}),
    Event.ABORT: frozenset({S.IDLE, S.ERROR, S.CONNECTING, S.OFFLINE}),
    Event.DISCONNECTED: frozenset({S.OFFLINE}),
    Event.CONNECT: frozenset({S.CONNECTING}),
}


def transition(state: AssistantState, event: Event,
               mode: ListenMode = ListenMode.MANUAL) -> AssistantState:
    """Новое состояние. Неизменное — если событие безопасно игнорируется.

    Бросает InvalidTransition на событие, которого в этом состоянии быть не должно.
    """
    if state is S.STOPPING:
        return state
    if event is Event.SHUTDOWN:
        return S.STOPPING
    if event is Event.DISCONNECTED and state is not S.OFFLINE:
        return S.OFFLINE
    if event is Event.ERROR:
        return S.ERROR
    if event is Event.TTS_STOP and state is S.SPEAKING:
        # manual: микрофон сам не включаем (ТЗ §9); auto: снова слушаем (как upstream)
        return S.IDLE if mode is ListenMode.MANUAL else S.LISTENING
    target = _TABLE.get(event, {}).get(state)
    if target is not None:
        return target
    if state in _NOOP.get(event, frozenset()):
        return state
    raise InvalidTransition(state, event)


def event_for(message: Message, direction: Direction) -> Event | None:
    """Событие автомата для сообщения; None — сообщение состояние не меняет (stt, llm, alert…)."""
    if direction is Direction.CLIENT_TO_SERVER:
        if isinstance(message, Listen):
            return {ListenState.START: Event.LISTEN_START,
                    ListenState.STOP: Event.LISTEN_STOP}.get(message.state)
        if isinstance(message, Abort):
            return Event.ABORT
        return None
    if isinstance(message, ServerHello):
        return Event.CONNECTED
    if isinstance(message, Tts):
        return {TtsState.START: Event.TTS_START, TtsState.STOP: Event.TTS_STOP}.get(message.state)
    return None
