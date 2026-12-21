"""Mock event player (ТЗ client/01 «Тестирование»): проигрывает сценарии протокола на лице.

Сценарии — tests/fixtures/protocol/scenarios/*.json (формат — README рядом с ними). События идут
через FaceEventDispatcher -> FaceAdapter, как от будущего WebSocket-клиента. Ожидаемые
состояния из сценария сверяются; расхождение — warning в логе и в итоговом счётчике.
"""

from __future__ import annotations

import logging
import math
import threading
from dataclasses import dataclass
from pathlib import Path

from core.states import PROTOCOL_ROOT
from protocol import Direction, scenario as sc
from protocol.audio import DEFAULT_FRAME_MS
from protocol_events import FaceEventDispatcher

from .adapter import FaceAdapter

log = logging.getLogger(__name__)

DEFAULT_SCENARIOS = PROTOCOL_ROOT / "tests" / "fixtures" / "protocol" / "scenarios"
PAUSE_BETWEEN_S = 2.0


@dataclass
class ReplayStats:
    scenarios: int = 0
    steps: int = 0
    mismatches: int = 0


def collect(paths: list[str]) -> list[Path]:
    """Файлы сценариев из списка файлов/каталогов; пусто — все стандартные."""
    out: list[Path] = []
    for raw in paths or [str(DEFAULT_SCENARIOS)]:
        p = Path(raw)
        out.extend(sorted(p.glob("*.json")) if p.is_dir() else [p])
    return out


def _audio(dispatcher: FaceEventDispatcher, frames: int, speed: float,
           stop: threading.Event) -> bool:
    """Имитация огибающей речи/голоса: по уровню на Opus-кадр. False — остановлено."""
    frame_s = DEFAULT_FRAME_MS / 1000 / speed
    for i in range(frames):
        level = 0.15 + 0.85 * abs(math.sin(i * 0.9)) * (0.6 + 0.4 * math.sin(i * 0.23))
        dispatcher.on_audio_level(level)
        if stop.wait(frame_s):
            return False
    dispatcher.on_audio_level(0.0)
    return True


def play(adapter: FaceAdapter, scenario: sc.Scenario, stop: threading.Event,
         speed: float = 1.0, stats: ReplayStats | None = None) -> bool:
    """Проиграть один сценарий. False — прервано через stop."""
    stats = stats or ReplayStats()
    log.info("replay: %s — %s", scenario.name, scenario.description)
    d = FaceEventDispatcher(adapter, mode=scenario.mode, initial=scenario.initial_state)
    for i, step in enumerate(scenario.steps):
        if stop.wait(step.delay / speed):
            return False
        if step.kind == "client":
            d.on_message(step.message, Direction.CLIENT_TO_SERVER)
        elif step.kind == "server":
            d.on_message(step.message, Direction.SERVER_TO_CLIENT)
        elif step.kind == "raw":
            d.on_text(step.raw)
        elif step.kind == "audio":
            if not _audio(d, step.frames, speed, stop):
                return False
        elif step.kind == "disconnect":
            d.on_disconnect()
        elif step.kind == "event":
            d.on_event(step.event)
        stats.steps += 1
        if step.expect is not None and d.state is not step.expect:
            stats.mismatches += 1
            log.warning("replay %s шаг %d: состояние %s, ожидалось %s", scenario.name, i,
                        d.state.value, step.expect.value)
    stats.scenarios += 1
    return True


def run_replay(adapter: FaceAdapter, stop: threading.Event, paths: list[str] | None = None,
               speed: float = 1.0, loop: bool = True, stats: ReplayStats | None = None) -> None:
    files = collect(paths or [])
    scenarios = [sc.load(f) for f in files]  # битый сценарий — ошибка сразу, до показа
    stats = stats or ReplayStats()
    while not stop.is_set():
        for scenario in scenarios:
            if not play(adapter, scenario, stop, speed, stats) or stop.wait(PAUSE_BETWEEN_S / speed):
                return
        log.info("replay: сценариев %d, шагов %d, расхождений состояний %d",
                 stats.scenarios, stats.steps, stats.mismatches)
        if not loop:
            break
