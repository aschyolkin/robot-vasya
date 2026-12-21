"""Интерфейсы провайдеров ASR / LLM / TTS. Реальные реализации — в server/providers/ (этапы 02, 03, 05).

Провайдер только возвращает результат: состояние сессии меняет DialogController. Ошибка провайдера —
исключение (любое): контроллер сообщит клиенту alert и останется работоспособным.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from protocol.animation import EMOTIONS, validate_hint

from .speech_output import SpeechCache


def sentence_hint(value: object) -> dict[str, Any] | None:
    """Отсутствие подсказки разрешает автовыбор, повреждённая отключает жест."""
    if value is None:
        return None
    return validate_hint(value) or {"emotion": "neutral", "gesture": "none", "intensity": 0}


@dataclass(frozen=True)
class ToolRequest:
    """LLM просит вызвать инструмент (function calling). Ничему здесь не доверяем — проверяет реестр."""
    id: str
    name: str
    arguments: Any


@dataclass(frozen=True)
class ToolResultForLlm:
    """Результат вызова, который возвращается LLM для следующего шага.
    arguments — JSON аргументов исходного вызова (OpenAI-совместимым API нужен сам вызов в контексте)."""
    call_id: str
    name: str
    ok: bool
    content: str
    arguments: str = "{}"


@dataclass(frozen=True)
class Turn:
    """Обмен репликами для истории диалога (текст без разметки интонации)."""
    user: str
    assistant: str


@dataclass(frozen=True)
class Reply:
    """Ответ LLM: эмоция для лица и предложения для TTS/субтитров — или просьба вызвать инструменты."""
    emotion: str
    sentences: list[str] = field(default_factory=list)
    tool_calls: list[ToolRequest] = field(default_factory=list)
    directions: list[dict[str, Any] | None] = field(default_factory=list)

    def direction_for(self, index: int, caption: str, sentence_id: int) -> dict[str, Any]:
        """Для вопроса ждём ответа, иначе клиент подбирает позу по эмоции."""
        hint = sentence_hint(self.directions[index]) if index < len(self.directions) else None
        if hint is None:
            emotion = self.emotion if self.emotion in EMOTIONS else "neutral"
            gesture = "listen" if caption.endswith("?") else "auto"
            hint = {"emotion": emotion, "gesture": gesture, "intensity": 0.55}
        return {"id": sentence_id, **hint}


class AsrProvider(Protocol):
    name: str

    async def transcribe(self, pcm: bytes, sample_rate: int) -> str:
        """PCM int16 mono -> текст (пустая строка — ничего не распознано)."""

    async def ready(self) -> bool:
        """Готов ли провайдер (модель загружена, сервис отвечает). Без секретов и путей."""


class LlmProvider(Protocol):
    name: str

    async def answer(self, text: str, *, tools: list[dict[str, Any]] | None = None,
                     tool_results: list[ToolResultForLlm] | None = None,
                     history: list[Turn] | None = None,
                     memories: list[str] | None = None) -> Reply:
        """Ответ на реплику пользователя. tools — схемы разрешённых инструментов (function calling);
        tool_results — результаты уже выполненных вызовов этого же запроса; history — предыдущие
        обмены этой сессии (ограниченные); memories — записи долговременной памяти устройства
        (передаётся, только если память включена). Если tools пуст — ответ текстом, без tool_calls."""

    async def ready(self) -> bool: ...


class TtsProvider(Protocol):
    name: str
    sample_rate: int

    async def synthesize(self, text: str) -> bytes:
        """Текст -> PCM int16 mono с частотой self.sample_rate."""

    async def ready(self) -> bool: ...


@dataclass
class Providers:
    asr: AsrProvider
    llm: LlmProvider
    tts: TtsProvider
    speech_cache: SpeechCache | None = None

    async def readiness(self) -> dict[str, bool]:
        result = {}
        for kind in ("asr", "llm", "tts"):
            try:
                result[kind] = bool(await getattr(self, kind).ready())
            except Exception:  # noqa: BLE001 — проверка готовности не должна ронять API
                result[kind] = False
        return result
