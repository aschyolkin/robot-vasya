"""Сценарии протокола (tests/fixtures/protocol/scenarios/*.json).

Один формат на три потребителя: тесты переходов состояний, симулятор сервера (client/03)
и mock event player лица (`--replay`). Описание формата — tests/fixtures/protocol/README.md.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from .codec import ProtocolError, decode, from_dict
from .messages import Direction, ListenMode, Message
from .states import AssistantState, Event, event_for, transition

log = logging.getLogger(__name__)

STEP_KINDS = ("client", "server", "raw", "audio", "disconnect", "event")
MAX_STEPS = 10_000
MAX_DELAY_S = 60.0


@dataclass(frozen=True)
class Step:
    kind: str                         # один из STEP_KINDS
    delay: float = 0.0                # пауза перед шагом, с
    message: Message | None = None    # для client/server
    raw: str | None = None            # для raw: text frame как есть (может быть битым)
    audio_from: str | None = None     # для audio: "client" | "server"
    frames: int = 0                   # для audio: число Opus-кадров
    event: Event | None = None        # для event: локальное событие клиента
    expect: AssistantState | None = None  # ожидаемое состояние клиента после шага
    note: str = ""


@dataclass(frozen=True)
class Scenario:
    name: str
    description: str
    initial_state: AssistantState
    mode: ListenMode
    steps: tuple[Step, ...]


def load(path: str | Path) -> Scenario:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return parse(data)


def parse(data: Any) -> Scenario:
    if not isinstance(data, dict) or not isinstance(data.get("steps"), list):
        raise ValueError("сценарий: нужен объект с массивом steps")
    if len(data["steps"]) > MAX_STEPS:
        raise ValueError("сценарий: слишком много шагов")
    steps = tuple(_step(i, s) for i, s in enumerate(data["steps"]))
    return Scenario(name=str(data.get("name", "")), description=str(data.get("description", "")),
                    initial_state=AssistantState.parse(data.get("initial_state", "CONNECTING")),
                    mode=ListenMode(data.get("mode", "manual")), steps=steps)


def _step(i: int, s: Any) -> Step:
    if not isinstance(s, dict):
        raise ValueError(f"шаг {i}: не объект")
    kinds = [k for k in STEP_KINDS if k in s]
    if len(kinds) > 1:
        raise ValueError(f"шаг {i}: несколько действий {kinds}")
    kind = kinds[0] if kinds else "wait"
    delay = float(s.get("delay", 0.0))
    if not 0.0 <= delay <= MAX_DELAY_S:
        raise ValueError(f"шаг {i}: delay вне 0..{MAX_DELAY_S}")
    expect = AssistantState.parse(s["state"]) if "state" in s else None
    common = dict(kind=kind, delay=delay, expect=expect, note=str(s.get("note", "")))
    try:
        if kind == "client":
            return Step(message=from_dict(s["client"], Direction.CLIENT_TO_SERVER), **common)
        if kind == "server":
            return Step(message=from_dict(s["server"], Direction.SERVER_TO_CLIENT), **common)
    except ProtocolError as exc:
        raise ValueError(f"шаг {i}: {exc}") from None
    if kind == "raw":
        if not isinstance(s["raw"], str):
            raise ValueError(f"шаг {i}: raw должен быть строкой")
        return Step(raw=s["raw"], **common)
    if kind == "audio":
        a = s["audio"]
        if a.get("from") not in ("client", "server") or not 0 < int(a.get("frames", 0)) <= 10_000:
            raise ValueError(f"шаг {i}: audio.from client|server, frames 1..10000")
        return Step(audio_from=a["from"], frames=int(a["frames"]), **common)
    if kind == "disconnect":
        return Step(event=Event.DISCONNECTED, **common)
    if kind == "event":
        return Step(event=Event(s["event"]), **common)
    return Step(**common)  # wait: только пауза и/или проверка состояния


def step_event(step: Step) -> Event | None:
    """Событие автомата состояний, которое вызывает шаг."""
    if step.event is not None:
        return step.event
    if step.message is not None:
        direction = (Direction.CLIENT_TO_SERVER if step.kind == "client"
                     else Direction.SERVER_TO_CLIENT)
        return event_for(step.message, direction)
    if step.raw is not None:
        try:
            return event_for(decode(step.raw, Direction.SERVER_TO_CLIENT),
                             Direction.SERVER_TO_CLIENT)
        except ProtocolError:
            return None  # битый кадр: warning у получателя, состояние не меняется
    return None


def walk(scenario: Scenario) -> Iterator[tuple[Step, AssistantState]]:
    """Прогнать сценарий через автомат: (шаг, состояние после шага). Без пауз и ввода-вывода."""
    state = scenario.initial_state
    for step in scenario.steps:
        event = step_event(step)
        if event is not None:
            state = transition(state, event, scenario.mode)
        yield step, state
