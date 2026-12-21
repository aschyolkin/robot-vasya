"""Контекст сессии, очередь истории и обязательный аудит действий."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import unittest
from collections import deque
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from server.api.main import create_app
from server.api.websocket import device_endpoint
from server.core.history_io import MAX_PENDING, HistoryIO
from server.providers.mock import MockAsr, MockLlm, MockTts
from server.services.providers import Providers, Turn
from server.storage import MemoryStore, StoreError
from server.storage.base import utcnow
from server.tests.helpers import headers, hello_dict, settings
from server.tools.registry import Tool, ToolCall, ToolContext, ToolRegistry

PG_DSN = os.environ.get("VASYA_TEST_PG_DSN", "")


class HistoryChecks:
    async def asyncSetUp(self) -> None:
        self.store = await self.make_store()
        self.addAsyncCleanup(self.store.close)
        self.history = deque(maxlen=2)
        self.io = HistoryIO(self.store, "dev-1", "client", "current", settings(history_enabled=True),
                            self.history)
        self.addAsyncCleanup(self.io.close)

    async def test_late_context_keeps_newest_and_skips_unpaired_rows(self) -> None:
        await self.store.open_session("dev-1", "client", "old")
        await self.store.add_turn("dev-1", "old", "1", "one")
        await self.store.add_turn("dev-1", "old", "2", "two")
        await self.store.add_turn("dev-1", "old", "3", "", {"reason": "failed"})
        await self.store.open_session("dev-1", "client", "other")
        await self.store.add_message("dev-1", "other", "assistant", "без вопроса")
        started, resume = asyncio.Event(), asyncio.Event()
        original = self.store.recent_messages

        async def delayed(*args):
            started.set()
            await resume.wait()
            return await original(*args)

        self.store.recent_messages = delayed
        self.io.start()
        await asyncio.wait_for(started.wait(), 1)
        self.history.append(Turn("4", "four"))
        resume.set()
        await asyncio.wait_for(self.io.restore(), 1)
        await self.io.restore()
        self.assertEqual(list(self.history), [Turn("2", "two"), Turn("4", "four")])

    async def test_full_queue_is_fifo_with_one_writer_and_independent_action(self) -> None:
        started, resume = asyncio.Event(), asyncio.Event()
        original = self.store.add_turn

        async def delayed(*args):
            started.set()
            await resume.wait()
            await original(*args)

        self.store.add_turn = delayed
        self.assertTrue(self.io.enqueue("0", "ok"))
        await asyncio.wait_for(started.wait(), 1)
        for i in range(1, MAX_PENDING):
            self.assertTrue(self.io.enqueue(str(i), "ok"))
        with self.assertLogs("server.core.history_io", "WARNING"):
            self.assertFalse(self.io.enqueue("overflow", "нет"))
        writers = [t for t in asyncio.all_tasks() if t.get_name() == "history-current"]
        self.assertEqual(len(writers), 1)
        actions = ToolRegistry()

        async def side_effect(args, ctx):
            self.assertEqual([r.status for r in await self.store.recent_tool_calls()], ["started"])
            return "готово"

        actions.register(Tool("save", "Записать", {"type": "object"}, side_effect, read_only=False))
        create_app(settings(), tools=actions, store=self.store)
        outcome = await actions.invoke(ToolCall("1", "save", {}), ToolContext("current", "r1"))
        self.assertTrue(outcome.ok)
        self.assertEqual([r.status for r in await self.store.recent_tool_calls()], ["ok"])
        resume.set()
        await asyncio.wait_for(self.io.close(), 1)
        await self.io.close()
        self.assertTrue(writers[0].done())
        rows = await self.store.recent_messages("dev-1", 100, utcnow() - dt.timedelta(hours=1))
        self.assertEqual([m.content for m in rows],
                         [text for i in range(MAX_PENDING) for text in (str(i), "ok")])

    async def test_hello_before_open_and_replacement_cancels_load(self) -> None:
        started, cancelled = asyncio.Event(), asyncio.Event()
        original = self.store.open_session

        async def delayed(dev, client, sid):
            if sid == "one":
                started.set()
                try:
                    await self.slow_read()
                finally:
                    cancelled.set()
            await original(dev, client, sid)

        self.store.open_session = delayed
        ids = iter(("one", "two"))
        app = create_app(settings(history_enabled=True), Providers(MockAsr(), MockLlm(), MockTts()),
                         session_id_factory=lambda: next(ids), store=self.store)

        async def connect():
            inputs, outputs = asyncio.Queue(), asyncio.Queue()
            inputs.put_nowait({"type": "websocket.receive", "text": json.dumps(hello_dict())})
            ws = SimpleNamespace(app=app, headers={k.lower(): v for k, v in headers().items()},
                                 accept=AsyncMock(), send_text=outputs.put, receive=inputs.get,
                                 application_state=None, close=AsyncMock())
            task = asyncio.create_task(device_endpoint(ws))

            async def disconnect():
                inputs.put_nowait({"type": "websocket.disconnect"})
                await asyncio.wait_for(task, 1)
            self.addAsyncCleanup(disconnect)
            hello = json.loads(await asyncio.wait_for(outputs.get(), 0.4))
            return hello["session_id"], ws

        with patch("server.core.history_io.RESTORE_TIMEOUT_S", 5.0):
            first, ws = await connect()
            self.assertEqual(first, "one")
            await asyncio.wait_for(started.wait(), 1)
            self.assertFalse(cancelled.is_set())
            second, _ = await connect()
            self.assertEqual(second, "two")
            self.assertTrue(cancelled.is_set())
            ws.close.assert_awaited_once()

    async def test_close_cancels_stuck_write_and_stops_accepting_turns(self) -> None:
        started, cancelled = asyncio.Event(), asyncio.Event()

        async def blocked(*args):
            started.set()
            try:
                await self.slow_read()
            finally:
                cancelled.set()

        self.store.add_turn = blocked
        self.store.close_session = AsyncMock(wraps=self.store.close_session)
        self.io.enqueue("q", "a")
        await asyncio.wait_for(started.wait(), 1)
        with patch("server.core.history_io.CLOSE_TIMEOUT_S", 0.2):
            with self.assertLogs("server.core.history_io", "WARNING"):
                await asyncio.wait_for(self.io.close(), 0.4)
        self.assertTrue(cancelled.is_set())
        self.store.close_session.assert_awaited_once_with("current")
        if self.store.name == "postgres":
            self.assertTrue(await self.store._val(
                "SELECT ended_at IS NOT NULL FROM sessions WHERE session_id = 'current'"))
        else:
            self.assertIsNotNone(self.store.sessions["current"]["ended_at"])
        self.assertFalse(self.io.enqueue("late", "no"))
        self.assertFalse(any(t.get_name() == "history-current" for t in asyncio.all_tasks()))

    async def test_failed_audit_rejects_confirmed_action(self) -> None:
        actions = ToolRegistry()
        handler = AsyncMock()
        actions.register(Tool("save", "Записать", {"type": "object"}, handler, read_only=False,
                              requires_confirmation=True, confirm_prompt="Записать?"))
        create_app(settings(), tools=actions, store=self.store)
        await self.fail_store()
        call, ctx = ToolCall("1", "save", {}), ToolContext("current", "r1")
        requested = await actions.invoke(call, ctx)
        self.assertEqual(requested.status, "confirmation_required")
        handler.assert_not_awaited()
        confirmed = actions.take_confirmation("current", requested.pending.id)
        outcome = await actions.invoke(call, ctx, confirmed=confirmed)
        self.assertEqual(outcome.error_code, "audit_unavailable")
        handler.assert_not_awaited()
        await self.io.restore()
        self.assertEqual(list(self.history), [])


class MemoryHistoryTest(HistoryChecks, unittest.IsolatedAsyncioTestCase):
    async def test_late_result_after_timeout_never_enters_context(self) -> None:
        await self.store.add_turn("dev-1", "old", "раньше", "история")
        read = self.store.recent_messages
        resume = asyncio.Event()

        async def delayed(*args):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                # Драйвер ещё освобождает подключение после истечения бюджета.
                await resume.wait()
            return await read(*args)

        self.store.recent_messages = delayed
        with patch("server.core.history_io.RESTORE_TIMEOUT_S", 0.03):
            await asyncio.wait_for(self.io.restore(), 0.2)
        resume.set()
        self.io.enqueue("новое", "ответ")
        await asyncio.wait_for(self.io.flush(), 0.5)
        self.assertEqual(list(self.history), [])

    async def make_store(self):
        return MemoryStore()

    async def slow_read(self) -> None:
        await asyncio.Event().wait()

    async def fail_store(self) -> None:
        self.store.add_tool_call = AsyncMock(side_effect=StoreError())
        self.store.open_session = AsyncMock(side_effect=StoreError())


@unittest.skipUnless(PG_DSN, "VASYA_TEST_PG_DSN не задан")
class PgHistoryTest(HistoryChecks, unittest.IsolatedAsyncioTestCase):
    async def make_store(self):
        from server.storage.pg import PgStore
        store = PgStore(PG_DSN)
        await store.start()
        await store._exec("TRUNCATE devices, sessions, messages, memories, tool_calls RESTART IDENTITY CASCADE")
        return store

    async def slow_read(self) -> None:
        await self.store._val("SELECT pg_sleep(5)")

    async def fail_store(self) -> None:
        await self.store.close()
