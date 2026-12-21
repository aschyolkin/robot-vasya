"""Тестовые сценарии этапа 1: работают только через FaceAdapter, как будущий контроллер."""

from __future__ import annotations

import logging
import random
import threading
import time

from core.states import AssistantState
from .adapter import EMOTIONS, FaceAdapter

log = logging.getLogger(__name__)


def _demo_steps() -> list[tuple[float, str, object]]:
    s = AssistantState
    steps: list[tuple[float, str, object]] = [
        (0.0, "caption", "Демо: состояния ассистента"),
        (0.0, "state", s.IDLE), (2.0, "blink", None),
        (1.5, "state", s.LISTENING), (0.0, "caption", "Слушаю…"),
        (2.5, "state", s.THINKING), (0.0, "caption", "Думаю…"),
        (2.5, "state", s.SPEAKING),
        (0.0, "caption", "Привет! Меня зовут Вася. Это проверка субтитров: длинная строка "
                         "должна аккуратно переноситься и обрезаться многоточием, если она "
                         "не помещается в три строки на экране монитора."),
    ]
    for level in (0.0, 0.3, 0.7, 1.0, 0.5, 0.0):
        steps.append((0.0, "mouth", level))
        steps.append((0.8, "sleep", None))
    steps += [
        (0.0, "state", s.ERROR), (0.0, "caption", "Ошибка сети (тест)"),
        (2.5, "state", s.IDLE), (0.0, "caption", None),
    ]
    for emotion in EMOTIONS + ("unknown-emotion",):
        steps.append((0.0, "caption", f"Эмоция: {emotion}"))
        steps.append((0.0, "emotion", emotion))
        steps.append((2.0, "sleep", None))
    steps.append((0.0, "caption", None))
    steps.append((0.0, "emotion", "neutral"))
    steps.append((2.0, "sleep", None))
    return steps


def run_demo(adapter: FaceAdapter, stop: threading.Event, loop: bool = True) -> None:
    while not stop.is_set():
        for delay, action, value in _demo_steps():
            if stop.wait(delay):
                return
            log.info("demo: %s %s", action, value)
            if action == "state":
                adapter.set_state(value)  # type: ignore[arg-type]
            elif action == "emotion":
                adapter.set_emotion(value)  # type: ignore[arg-type]
            elif action == "caption":
                adapter.set_caption(value)  # type: ignore[arg-type]
            elif action == "mouth":
                adapter.set_mouth_level(value)  # type: ignore[arg-type]
            elif action == "blink":
                adapter.blink()
        if not loop:
            break


def run_stress(adapter: FaceAdapter, stop: threading.Event, rate: int = 1000) -> None:
    """Поток случайных команд с частотой ~rate в секунду."""
    rng = random.Random()
    states = list(AssistantState)
    states.remove(AssistantState.STOPPING)
    sent = 0
    started = time.monotonic()
    period = 1.0 / max(1, rate)
    while not stop.is_set():
        roll = rng.random()
        if roll < 0.2:
            adapter.set_state(rng.choice(states))
        elif roll < 0.4:
            adapter.set_emotion(rng.choice(EMOTIONS))
        elif roll < 0.45:
            adapter.set_caption(rng.choice([None, "Стресс-тест", "Очень длинный субтитр " * 8]))
        elif roll < 0.46:
            adapter.blink()
        else:
            adapter.set_mouth_level(rng.random())
        sent += 1
        stop.wait(period)
    log.info("stress: отправлено %d команд за %.1f с", sent, time.monotonic() - started)


def start_thread(target, *args) -> threading.Thread:
    thread = threading.Thread(target=target, args=args, daemon=True, name=target.__name__)
    thread.start()
    return thread
