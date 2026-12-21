"""Заглушки ASR / LLM / TTS: сквозной цикл без моделей и без DeepSeek (этап server/01).

Ответы совпадают со сценарием tests/fixtures/protocol/scenarios/full_cycle.json. Можно включить
задержку и отказ — для тестов отмены и устойчивости API.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import math
import struct
from typing import Any

from protocol.audio import DOWNLINK_SAMPLE_RATE

from ..services.providers import Providers, Reply, ToolRequest, ToolResultForLlm


class MockAsr:
    """Возвращает заданные фразы по кругу (без звука — пустая строка)."""

    name = "mock"

    def __init__(self, text: str | list[str] = "Вася, какая сегодня погода?", delay: float = 0.0,
                 fail: bool = False) -> None:
        texts = [text] if isinstance(text, str) else [t for t in text if t] or [""]
        self._texts = itertools.cycle(texts)
        self.delay, self.fail = delay, fail
        self.calls = 0

    async def transcribe(self, pcm: bytes, sample_rate: int) -> str:
        self.calls += 1
        await asyncio.sleep(self.delay)
        if self.fail:
            raise RuntimeError("mock ASR: отказ")
        return next(self._texts) if pcm else ""

    async def ready(self) -> bool:
        return not self.fail


# Правила «вызова инструментов» заглушки: (слова в реплике, инструмент, аргументы).
# Настоящий выбор инструмента — DeepSeek (этап server/05); здесь — чтобы проверить цепочку.
TOOL_RULES: list[tuple[tuple[str, ...], str, dict[str, Any]]] = [
    (("потише", "тише"), "device_audio_speaker_set_volume", {"volume": 40}),
    (("погромче", "громче"), "device_audio_speaker_set_volume", {"volume": 80}),
    (("темнее", "приглуши"), "device_screen_set_brightness", {"brightness": 40}),
    (("ярче",), "device_screen_set_brightness", {"brightness": 100}),
    (("чувствуешь", "состояние", "как дела"), "device_get_device_status", {}),
    (("который час", "сколько времени", "время"), "get_time", {}),
    (("сервер",), "get_server_status", {}),
]


class MockLlm:
    name = "mock"

    def __init__(self, reply: Reply | None = None, delay: float = 0.0, fail: bool = False,
                 rules: list[tuple[tuple[str, ...], str, dict[str, Any]]] | None = None) -> None:
        self.reply = reply or Reply("happy", ["Сегодня солнечно, плюс двенадцать.",
                                              "Вечером возможен небольшой дождь."])
        self.delay, self.fail = delay, fail
        self.rules = TOOL_RULES if rules is None else rules
        self.calls: list[dict[str, Any]] = []   # для тестов: что получала заглушка

    async def answer(self, text: str, *, tools: list[dict[str, Any]] | None = None,
                     tool_results: list[ToolResultForLlm] | None = None,
                     history: list[Any] | None = None,
                     memories: list[str] | None = None) -> Reply:
        self.calls.append({"text": text, "tools": [t["function"]["name"] for t in tools or []],
                           "results": list(tool_results or []), "history": list(history or []),
                           "memories": memories})
        await asyncio.sleep(self.delay)
        if self.fail:
            raise RuntimeError("mock LLM: отказ")
        low = text.lower()
        rule = next((r for r in self.rules if any(w in low for w in r[0])), None)
        if rule is None:
            return self.reply
        _, tool, args = rule
        if tool_results:
            return _phrase(tool_results[-1])
        if tools is None or tool not in {t["function"]["name"] for t in tools}:
            return Reply("bored", ["Этого я пока не умею. И не очень-то хотелось."])
        return Reply("thinking", [], [ToolRequest(f"call-{len(self.calls)}", tool, dict(args))])

    async def ready(self) -> bool:
        return not self.fail


def _phrase(r: ToolResultForLlm) -> Reply:
    """Ответ по результату инструмента — в характере Васи."""
    if not r.ok:
        return Reply("irritated", [f"Не вышло. {r.content}"])
    if r.name == "device_audio_speaker_set_volume":
        return Reply("sarcastic", ["Ладно, поменял громкость. Доволен?"])
    if r.name == "device_screen_set_brightness":
        return Reply("smug", ["Яркость поменял. Красоту не испортишь."])
    try:
        data = json.loads(r.content)
    except ValueError:
        data = {}
    if r.name == "get_time" and isinstance(data, dict):
        return Reply("bored", [f"Сейчас {data.get('time', '?')}, {data.get('weekday', '')}."])
    if r.name == "device_get_device_status" and isinstance(data, dict):
        temp = data.get("temperature_c")
        parts = [f"Громкость {data.get('volume', '?')}, яркость {data.get('brightness', '?')}."]
        if temp is not None:
            parts.append(f"Процессор греется до {round(temp)} градусов. Жить можно.")
        return Reply("smug", parts)
    if r.name == "get_server_status" and isinstance(data, dict):
        return Reply("neutral", [f"Сервер работает, устройств на связи: {data.get('sessions', '?')}."])
    return Reply("neutral", ["Готово."])


class MockTts:
    """Тихий тон 440 Гц фиксированной длины на предложение (по умолчанию 30 кадров по 60 мс)."""

    name = "mock"
    sample_rate = DOWNLINK_SAMPLE_RATE

    def __init__(self, seconds: float = 1.8, delay: float = 0.0, fail: bool = False) -> None:
        self.seconds, self.delay, self.fail = seconds, delay, fail

    async def synthesize(self, text: str) -> bytes:
        await asyncio.sleep(self.delay)
        if self.fail:
            raise RuntimeError("mock TTS: отказ")
        n = round(self.sample_rate * self.seconds)
        step = 2 * math.pi * 440 / self.sample_rate
        return b"".join(struct.pack("<h", int(3000 * math.sin(i * step))) for i in range(n))

    async def ready(self) -> bool:
        return not self.fail


def build(*args: Any, **kwargs: Any) -> Providers:
    """Совместимость со старыми импортами тестов и стендов."""
    from .factory import build as create
    return create(*args, **kwargs)
