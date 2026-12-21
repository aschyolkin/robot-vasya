"""Внутренние состояния сессии сервера (ТЗ server/01) и допустимые переходы.

Меняет состояние только DialogController; провайдеры (ASR/LLM/TTS) возвращают результат и
состояние не трогают. Наружу (клиенту) состояние уходит событиями протокола: listen/stt/llm/tts/alert.
"""

from __future__ import annotations

from enum import Enum


class ServerState(str, Enum):
    IDLE = "IDLE"
    LISTENING = "LISTENING"
    TRANSCRIBING = "TRANSCRIBING"
    THINKING = "THINKING"
    EXECUTING_TOOL = "EXECUTING_TOOL"
    SYNTHESIZING = "SYNTHESIZING"
    SPEAKING = "SPEAKING"
    ERROR = "ERROR"
    DISCONNECTED = "DISCONNECTED"


class ServerEvent(str, Enum):
    LISTEN_START = "listen_start"
    LISTEN_STOP = "listen_stop"
    TRANSCRIBED = "transcribed"
    TOOL_CALL = "tool_call"
    TOOL_DONE = "tool_done"
    ANSWERED = "answered"        # LLM ответил
    TTS_START = "tts_start"
    TTS_DONE = "tts_done"
    ABORT = "abort"
    FAIL = "fail"
    RECOVER = "recover"
    DISCONNECT = "disconnect"


class InvalidServerTransition(ValueError):
    def __init__(self, state: ServerState, event: ServerEvent) -> None:
        super().__init__(f"событие {event.value} недопустимо в состоянии {state.value}")
        self.state, self.event = state, event


S, E = ServerState, ServerEvent
BUSY = frozenset({S.TRANSCRIBING, S.THINKING, S.EXECUTING_TOOL, S.SYNTHESIZING, S.SPEAKING})

_TABLE: dict[ServerEvent, dict[ServerState, ServerState]] = {
    E.LISTEN_START: {S.IDLE: S.LISTENING},
    E.LISTEN_STOP: {S.LISTENING: S.TRANSCRIBING},
    E.TRANSCRIBED: {S.TRANSCRIBING: S.THINKING},
    E.TOOL_CALL: {S.THINKING: S.EXECUTING_TOOL},
    E.TOOL_DONE: {S.EXECUTING_TOOL: S.THINKING},
    E.ANSWERED: {S.THINKING: S.SYNTHESIZING},
    E.TTS_START: {S.SYNTHESIZING: S.SPEAKING, S.SPEAKING: S.SPEAKING},
    E.TTS_DONE: {S.SPEAKING: S.IDLE, S.SYNTHESIZING: S.IDLE},
    E.ABORT: {s: S.IDLE for s in BUSY | {S.LISTENING}},
    E.RECOVER: {S.ERROR: S.IDLE},
}
# безопасно игнорируются (гонки сети): abort в IDLE, повторный listen stop и т.п.
_NOOP: dict[ServerEvent, frozenset[ServerState]] = {
    E.ABORT: frozenset({S.IDLE, S.ERROR}),
    E.LISTEN_STOP: frozenset({S.IDLE} | BUSY),
}


def next_state(state: ServerState, event: ServerEvent) -> ServerState:
    if state is S.DISCONNECTED:
        return state
    if event is E.DISCONNECT:
        return S.DISCONNECTED
    if event is E.FAIL:
        return S.ERROR
    target = _TABLE.get(event, {}).get(state)
    if target is not None:
        return target
    if state in _NOOP.get(event, frozenset()):
        return state
    raise InvalidServerTransition(state, event)
