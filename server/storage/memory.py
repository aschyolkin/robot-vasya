"""Хранилище в оперативной памяти: без VASYA_DB_DSN (и для тестов). Перезапуск всё стирает."""

from __future__ import annotations

import datetime as dt
import itertools
from collections import OrderedDict, deque
from collections.abc import ValuesView
from dataclasses import replace
from typing import Any

from .base import (MemoryItem, Message, PurgeResult, StoreError, ToolCallRecord, check_memory, check_message,
                   utcnow)

MAX_MESSAGES = 5000
MAX_TOOL_CALLS = 2000
MAX_MEMORIES = 1000


class MemoryStore:
    name = "memory"

    def __init__(self) -> None:
        self.devices: dict[str, dict[str, Any]] = {}
        self.sessions: dict[str, dict[str, Any]] = {}
        self.messages: deque[tuple[str, Message]] = deque(maxlen=MAX_MESSAGES)   # (device_id, msg)
        self.memories: dict[int, MemoryItem] = {}
        self._tool_calls: OrderedDict[int, tuple[str | None, ToolCallRecord]] = OrderedDict()
        self._tool_ids = itertools.count(1)
        self._ids = itertools.count(1)

    async def start(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def ready(self) -> bool:
        return True

    async def open_session(self, device_id: str, client_id: str, session_id: str) -> None:
        now = utcnow()
        dev = self.devices.setdefault(device_id, {"client_id": client_id, "first_seen": now})
        dev.update(client_id=client_id, last_seen=now)
        self.sessions[session_id] = {"device_id": device_id, "started_at": now, "ended_at": None}

    async def close_session(self, session_id: str) -> None:
        if session_id in self.sessions:
            self.sessions[session_id]["ended_at"] = utcnow()

    async def add_turn(self, device_id: str, session_id: str, user: str, answer: str,
                       meta: dict[str, Any] | None = None) -> None:
        if answer == "":
            await self.add_message(device_id, session_id, "user", user, meta)
            return
        now = utcnow()
        question = Message(session_id, "user", check_message("user", user), now)
        reply = Message(session_id, "assistant", check_message("assistant", answer), now,
                        dict(meta or {}))
        self.messages.extend(((device_id, question), (device_id, reply)))

    async def add_message(self, device_id: str, session_id: str, role: str, content: str,
                          meta: dict[str, Any] | None = None, *,
                          at: dt.datetime | None = None) -> None:
        content = check_message(role, content)
        self.messages.append((device_id, Message(session_id, role, content, at or utcnow(),
                                                 dict(meta or {}))))

    async def recent_messages(self, device_id: str, limit: int,
                              since: dt.datetime) -> list[Message]:
        rows = [m for d, m in self.messages if d == device_id and m.created_at >= since]
        rows.sort(key=lambda m: m.created_at)
        return rows[-limit:] if limit > 0 else []

    async def delete_history(self, device_id: str | None = None) -> int:
        keep = [(d, m) for d, m in self.messages if device_id is not None and d != device_id]
        n = len(self.messages) - len(keep)
        self.messages = deque(keep, maxlen=MAX_MESSAGES)
        return n

    async def add_memory(self, device_id: str, content: str, category: str, source: str,
                         session_id: str | None = None) -> MemoryItem:
        content, category = check_memory(content, category)
        if len(self.memories) >= MAX_MEMORIES:
            raise ValueError("память переполнена")
        item = MemoryItem(next(self._ids), device_id, content, category, source, utcnow(),
                          session_id)
        self.memories[item.id] = item
        return item

    async def list_memories(self, device_id: str, limit: int = 50,
                            category: str | None = None) -> list[MemoryItem]:
        rows = [m for m in self.memories.values() if m.device_id == device_id
                and (category is None or m.category == category)]
        return sorted(rows, key=lambda m: m.id)[:limit]

    async def all_memories(self, limit: int = 200) -> list[MemoryItem]:
        return sorted(self.memories.values(), key=lambda m: m.id)[:limit]

    async def delete_memories(self, device_id: str | None, ids: list[int]) -> int:
        n = 0
        for i in ids:
            m = self.memories.get(i)
            if m is not None and (device_id is None or m.device_id == device_id):
                del self.memories[i]
                n += 1
        return n

    @property
    def tool_calls(self) -> ValuesView[tuple[str | None, ToolCallRecord]]:
        return self._tool_calls.values()

    async def add_tool_call(self, device_id: str | None, rec: ToolCallRecord) -> int:
        if len(self._tool_calls) >= MAX_TOOL_CALLS:
            self._tool_calls.popitem(last=False)
        key = next(self._tool_ids)
        self._tool_calls[key] = device_id, rec
        return key

    async def finish_tool_call(self, key: int, status: str, error_code: str | None,
                               duration_ms: int) -> None:
        if key not in self._tool_calls or self._tool_calls[key][1].status != "started":
            raise StoreError("нет начатого действия")
        device_id, rec = self._tool_calls[key]
        self._tool_calls[key] = device_id, replace(rec, status=status, error_code=error_code,
                                                    duration_ms=duration_ms)

    async def recent_tool_calls(self, limit: int = 50) -> list[ToolCallRecord]:
        return [r for _, r in list(self.tool_calls)[-limit:]]

    async def purge(self, *, history_days: int, audit_days: int,
                    now: dt.datetime | None = None) -> PurgeResult:
        now = now or utcnow()
        h_cut = now - dt.timedelta(days=history_days)
        a_cut = now - dt.timedelta(days=audit_days)
        s_cut = now - dt.timedelta(days=max(history_days, audit_days))
        before = len(self.messages)
        self.messages = deque(((d, m) for d, m in self.messages if m.created_at >= h_cut),
                              maxlen=MAX_MESSAGES)
        msgs = before - len(self.messages)
        before = len(self.tool_calls)
        self._tool_calls = OrderedDict((k, pair) for k, pair in self._tool_calls.items()
                                       if pair[1].created_at >= a_cut)
        calls = before - len(self.tool_calls)
        old = [s for s, v in self.sessions.items() if v["started_at"] < s_cut]
        for s in old:
            del self.sessions[s]
        return PurgeResult(msgs, calls, len(old))
