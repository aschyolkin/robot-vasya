"""Хранилище истории, памяти и аудита (ТЗ server/09): общий интерфейс и записи.

В хранилище только текст и метаданные: никакого аудио (типы полей — str/int), никаких ключей
(секреты вырезает вызывающий код через services.secrets_filter). Все записи привязаны к device_id:
одно устройство не видит историю и память другого.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any, Protocol

ROLES = ("user", "assistant", "tool")
MAX_MESSAGE_CHARS = 2000
MAX_MEMORY_CHARS = 300
MEMORY_CATEGORIES = ("личное", "предпочтения", "дом", "люди", "расписание", "другое")


class StoreError(RuntimeError):
    """Сбой хранилища (без SQL и данных в тексте)."""


@dataclass(frozen=True)
class Message:
    session_id: str
    role: str
    content: str
    created_at: dt.datetime
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MemoryItem:
    id: int
    device_id: str
    content: str
    category: str
    source: str            # voice | api — кто инициировал сохранение
    created_at: dt.datetime
    session_id: str | None = None

    def for_llm(self) -> dict[str, Any]:
        return {"id": self.id, "date": self.created_at.strftime("%Y-%m-%d"),
                "category": self.category, "text": self.content}


@dataclass(frozen=True)
class ToolCallRecord:
    """Аудит вызова инструмента (из registry.AuditEntry): без значений аргументов."""
    session_id: str
    request_id: str
    call_id: str
    tool: str
    category: str
    read_only: bool
    status: str
    error_code: str | None
    duration_ms: int
    arg_keys: tuple[str, ...]
    confirmation_id: str | None
    created_at: dt.datetime


@dataclass(frozen=True)
class PurgeResult:
    messages: int = 0
    tool_calls: int = 0
    sessions: int = 0


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def check_message(role: str, content: str) -> str:
    if role not in ROLES:
        raise ValueError(f"роль {role!r} не из {ROLES}")
    if not isinstance(content, str):
        raise TypeError("в историю — только текст")
    return content[:MAX_MESSAGE_CHARS]


def check_memory(content: str, category: str) -> tuple[str, str]:
    if not isinstance(content, str) or not content.strip():
        raise ValueError("пустая запись памяти")
    category = category if category in MEMORY_CATEGORIES else "другое"
    return content.strip()[:MAX_MEMORY_CHARS], category


class Store(Protocol):
    name: str

    async def start(self) -> None: ...
    async def close(self) -> None: ...
    async def ready(self) -> bool: ...

    # устройства и сессии
    async def open_session(self, device_id: str, client_id: str, session_id: str) -> None: ...
    async def close_session(self, session_id: str) -> None: ...

    # история
    async def add_turn(self, device_id: str, session_id: str, user: str, answer: str,
                       meta: dict[str, Any] | None = None) -> None:
        """Атомарная пара. Если ответ не прозвучал, остаётся только user с метаданными."""
    async def add_message(self, device_id: str, session_id: str, role: str, content: str,
                          meta: dict[str, Any] | None = None, *,
                          at: dt.datetime | None = None) -> None: ...
    async def recent_messages(self, device_id: str, limit: int,
                              since: dt.datetime) -> list[Message]:
        """Последние limit сообщений устройства не старше since, по возрастанию времени."""
    async def delete_history(self, device_id: str | None = None) -> int: ...

    # долговременная память
    async def add_memory(self, device_id: str, content: str, category: str, source: str,
                         session_id: str | None = None) -> MemoryItem: ...
    async def list_memories(self, device_id: str, limit: int = 50,
                            category: str | None = None) -> list[MemoryItem]: ...
    async def all_memories(self, limit: int = 200) -> list[MemoryItem]: ...
    async def delete_memories(self, device_id: str | None, ids: list[int]) -> int:
        """Удалить записи с этими id (только своего устройства; None — любого, для админ-API)."""

    # аудит инструментов
    async def add_tool_call(self, device_id: str | None, rec: ToolCallRecord) -> int: ...
    async def finish_tool_call(self, key: int, status: str, error_code: str | None,
                               duration_ms: int) -> None: ...
    async def recent_tool_calls(self, limit: int = 50) -> list[ToolCallRecord]: ...

    # хранение
    async def purge(self, *, history_days: int, audit_days: int,
                    now: dt.datetime | None = None) -> PurgeResult: ...
