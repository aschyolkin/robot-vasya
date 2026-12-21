"""Ввод и вывод истории одной сессии. Аудит действий идёт отдельно от этой очереди."""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
from collections import deque
from typing import Any

from ..services.providers import Turn
from ..storage import Store
from ..storage.base import utcnow
from .config import Settings

log = logging.getLogger(__name__)

RESTORE_TIMEOUT_S = 0.5       # общий бюджет регистрации в БД и чтения контекста
WRITE_TIMEOUT_S = 3.0
CLOSE_TIMEOUT_S = 0.5         # на всю очередь и завершение сессии
MAX_PENDING = 16             # включая текущую запись


class HistoryIO:
    def __init__(self, store: Store | None, device_id: str, client_id: str, session_id: str,
                 settings: Settings, history: deque[Turn]) -> None:
        self._store = store if device_id else None
        self._device_id, self._client_id, self._sid = device_id, client_id, session_id
        self._settings = settings
        self._history = history
        self._deadline = 0.0
        self._loader: asyncio.Task[None] | None = None
        self._writer: asyncio.Task[None] | None = None
        self._pending: deque[tuple[str, str, dict[str, Any]]] = deque()
        self._opened = False
        self._closed = False

    def start(self) -> None:
        if self._store is not None and self._loader is None and not self._closed:
            self._deadline = asyncio.get_running_loop().time() + RESTORE_TIMEOUT_S
            self._loader = asyncio.create_task(self._load(self._store), name=f"restore-{self._sid}")

    async def _open(self, store: Store) -> None:
        if not self._opened:
            await store.open_session(self._device_id, self._client_id, self._sid)
            self._opened = True

    async def _load(self, store: Store) -> None:
        s = self._settings
        try:
            async with asyncio.timeout_at(self._deadline):
                await self._open(store)
                if not s.history_enabled or s.history_restore_messages <= 0:
                    return
                since = utcnow() - dt.timedelta(hours=s.history_restore_max_age_h)
                rows = await store.recent_messages(self._device_id, s.history_restore_messages, since)
        except Exception as exc:  # сбой хранилища не прерывает диалог; данные не логируем
            log.warning("сессия %s: контекст недоступен (%s)", self._sid, type(exc).__name__)
            return
        if self._closed or asyncio.get_running_loop().time() >= self._deadline:
            return
        restored = []
        question = None
        for row in rows:
            if row.role == "user":
                question = row
            elif row.role == "assistant" and question is not None:
                if row.session_id == question.session_id:
                    restored.append(Turn(question.content[:500], row.content[:800]))
                question = None
        # Между запуском и чтением уже могли появиться новые реплики. При заполнении
        # deque вытесняем старую историю, никогда не вытесняем данные текущего сеанса.
        limit = self._history.maxlen
        free = len(restored) if limit is None else limit - len(self._history)
        if free > 0:
            self._history.extendleft(reversed(restored[-free:]))

    async def restore(self) -> None:
        """Отмена одного запроса не отменяет восстановление всей сессии."""
        self.start()
        if self._loader is not None and not self._loader.done():
            remaining = self._deadline - asyncio.get_running_loop().time()
            if remaining > 0:
                await asyncio.wait({self._loader}, timeout=remaining)

    def enqueue(self, user: str, answer: str, meta: dict[str, Any] | None = None) -> bool:
        """При переполнении пропускаем целиком новый обмен. Принятые остаются в FIFO."""
        if self._closed or not self._settings.history_enabled or self._store is None or not user:
            return False
        if len(self._pending) >= MAX_PENDING:
            log.warning("сессия %s: очередь истории полна, новый обмен пропущен", self._sid)
            return False
        self.start()
        self._pending.append((user, answer, dict(meta or {})))
        if self._writer is None or self._writer.done():
            self._writer = asyncio.create_task(self._write(self._store), name=f"history-{self._sid}")
        return True

    async def _write(self, store: Store) -> None:
        # Сначала снимок старого контекста, затем INSERT. Повтор INSERT после
        # таймаута опасен, поскольку сервер уже мог зафиксировать транзакцию.
        if self._loader is not None:
            await asyncio.wait({self._loader})
        while self._pending:
            user, answer, meta = self._pending[0]
            try:
                async with asyncio.timeout(WRITE_TIMEOUT_S):
                    await self._open(store)
                    await store.add_turn(self._device_id, self._sid, user, answer, meta)
            except Exception as exc:
                log.warning("сессия %s: обмен не записан (%s)", self._sid, type(exc).__name__)
            self._pending.popleft()

    async def flush(self) -> None:
        if self._writer is not None and not self._writer.done():
            await asyncio.wait({self._writer})

    async def close(self) -> None:
        if self._closed or self._store is None:
            return
        self._closed = True
        deadline = asyncio.get_running_loop().time() + CLOSE_TIMEOUT_S
        tasks = {t for t in (self._loader, self._writer) if t and not t.done()}
        if self._loader is not None:
            self._loader.cancel()
        try:
            # 70% бюджета на очередь, до 10% на отмену SQL, остаток на ended_at.
            if tasks:
                _, slow = await asyncio.wait(tasks, timeout=CLOSE_TIMEOUT_S * 0.7)
                if slow:
                    log.warning("сессия %s: таймаут очереди, не подтверждено обменов %d",
                                self._sid, len(self._pending))
                    for task in slow:
                        task.cancel()
                    await asyncio.wait(slow, timeout=CLOSE_TIMEOUT_S * 0.1)
            if self._opened:
                async with asyncio.timeout_at(deadline):
                    await self._store.close_session(self._sid)
        except Exception as exc:
            log.warning("сессия %s: закрытие хранилища (%s), не подтверждено обменов %d",
                        self._sid, type(exc).__name__, len(self._pending))
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            if self._writer is None or self._writer.done():
                self._pending.clear()
