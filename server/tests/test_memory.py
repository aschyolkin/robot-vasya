"""server/09: история, долговременная память, фильтр секретов, аудит, хранение без аудио.

Хранилище проверяется одним набором тестов на MemoryStore и (если задан VASYA_TEST_PG_DSN) на
PostgreSQL. Пример: docker run --rm -d -e POSTGRES_PASSWORD=t -p 127.0.0.1:55432:5432 postgres:18
и VASYA_TEST_PG_DSN=postgresql://postgres:t@127.0.0.1:55432/postgres.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import json
import os
import unittest
import warnings

warnings.filterwarnings("ignore", message=".*httpx.*")

from fastapi.testclient import TestClient  # noqa: E402

from server.api.main import WS_PATH, create_app  # noqa: E402
from server.core.dialog_controller import DialogController  # noqa: E402
from server.providers.mock import MockAsr, MockLlm, MockTts  # noqa: E402
from server.services.providers import Providers, Reply  # noqa: E402
from server.services.secrets_filter import REDACTED_MESSAGE, find_secret, redact  # noqa: E402
from server.storage import MemoryStore, ToolCallRecord  # noqa: E402
from server.storage.base import utcnow  # noqa: E402
from server.tools.builtin import register_builtin  # noqa: E402
from server.tools.memory_tools import register_memory_tools  # noqa: E402
from server.tools.registry import ToolRegistry  # noqa: E402
from server.tests.helpers import (SID, TOKEN, FakeTransport, client_hello, headers,  # noqa: E402
                                  hello_dict, listen, settings, speech_packets)

PG_DSN = os.environ.get("VASYA_TEST_PG_DSN", "")


# --- фильтр секретов ------------------------------------------------------------------------------

class SecretsFilterTest(unittest.TestCase):
    def test_find_secret(self) -> None:
        for text in ("мой пароль от вайфая кукуруза", "пин-код 1234", "Запомни PIN 4321",
                     "ключ API sk-abcdefghijklmnop1234", "токен доступа к роутеру",
                     "карта 4111 1111 1111 1111", "код из смс 552211",
                     "ghp_abcdefghijklmnopqrstuvwxyz0123", "a3f9c2e81b7d4f60a9e2c5b81d7f3e4a"):
            self.assertIsNotNone(find_secret(text), text)
        for text in ("Андрей любит чай без сахара", "у кота аллергия на курицу",
                     "телефон мамы +7 916 123 45 67", "день рождения 12 марта 1990 года",
                     "номер квартиры 15"):
            self.assertIsNone(find_secret(text), text)

    def test_redact(self) -> None:
        self.assertEqual(redact("мой пароль qwerty"), REDACTED_MESSAGE)
        self.assertEqual(redact("вот ключ sk-abcdefghijklmnop1234 держи"), "вот ключ *** держи")
        self.assertEqual(redact("карта 4111-1111-1111-1111."), "карта ***.")
        self.assertEqual(redact("токен-слово тут", ()), REDACTED_MESSAGE)
        self.assertEqual(redact("сервер secret-value-1 ок", ("secret-value-1",)), "сервер *** ок")
        self.assertEqual(redact("Сколько времени?"), "Сколько времени?")


# --- контракт хранилища ---------------------------------------------------------------------------

class StoreContract:
    """Набор тестов для любого Store; make_store — в наследнике."""

    async def make_store(self):  # pragma: no cover - переопределяется
        raise NotImplementedError

    async def asyncSetUp(self) -> None:
        self.store = await self.make_store()
        self.addAsyncCleanup(self.store.close)
        await self.store.open_session("dev-1", "cli-1", "s-1")
        await self.store.open_session("dev-2", "cli-2", "s-2")

    async def test_messages_limit_order_and_isolation(self) -> None:
        st = self.store
        for i in range(6):
            await st.add_message("dev-1", "s-1", "user" if i % 2 == 0 else "assistant", f"m{i}")
        await st.add_message("dev-2", "s-2", "user", "чужое")
        since = utcnow() - dt.timedelta(hours=1)
        rows = await st.recent_messages("dev-1", 4, since)
        self.assertEqual([m.content for m in rows], ["m2", "m3", "m4", "m5"])
        self.assertEqual([m.content for m in await st.recent_messages("dev-2", 10, since)], ["чужое"])
        self.assertEqual(await st.recent_messages("dev-1", 0, since), [])

    async def test_message_types_and_roles(self) -> None:
        with self.assertRaises(ValueError):
            await self.store.add_message("dev-1", "s-1", "system", "x")
        with self.assertRaises(TypeError):                       # аудио (bytes) не принимается
            await self.store.add_message("dev-1", "s-1", "user", b"\x00\x01")  # type: ignore[arg-type]
        await self.store.add_message("dev-1", "s-1", "assistant", "x" * 5000, {"tools": ["get_time"]})
        m = (await self.store.recent_messages("dev-1", 1, utcnow() - dt.timedelta(hours=1)))[0]
        self.assertEqual(len(m.content), 2000)
        self.assertEqual(m.meta, {"tools": ["get_time"]})

    async def test_turn_order_and_unspoken_answer(self) -> None:
        st = self.store
        await st.add_turn("dev-1", "s-1", "вопрос", "ответ", {"reason": "completed"})
        await st.add_turn("dev-1", "s-1", "другой", "", {"reason": "failed"})
        with self.assertRaises(TypeError):
            await st.add_turn("dev-1", "s-1", "не сохранится", b"audio")
        rows = await st.recent_messages("dev-1", 10, utcnow() - dt.timedelta(hours=1))
        self.assertEqual([(m.role, m.content, m.meta) for m in rows], [
            ("user", "вопрос", {}), ("assistant", "ответ", {"reason": "completed"}),
            ("user", "другой", {"reason": "failed"})])

    async def test_action_audit_updates_one_record(self) -> None:
        st = self.store
        rec = ToolCallRecord("s-1", "s-1/1", "c1", "save", "memory", False,
                             "started", None, 0, (), "yes", utcnow())
        key = await st.add_tool_call("dev-1", rec)
        await st.finish_tool_call(key, "error", "denied", 12)
        self.assertEqual(await st.recent_tool_calls(), [
            dataclasses.replace(rec, status="error", error_code="denied", duration_ms=12)])

    async def test_retention(self) -> None:
        st = self.store
        old = utcnow() - dt.timedelta(days=10)
        await st.add_message("dev-1", "s-1", "user", "старое", at=old)
        await st.add_message("dev-1", "s-1", "user", "новое")
        await st.add_tool_call("dev-1", ToolCallRecord("s-1", "s-1/1", "c1", "get_time", "info", True,
                                                       "ok", None, 3, (), None, old))
        await st.add_tool_call("dev-1", ToolCallRecord("s-1", "s-1/2", "c2", "get_time", "info", True,
                                                       "ok", None, 3, (), None, utcnow()))
        r = await st.purge(history_days=7, audit_days=30)
        self.assertEqual((r.messages, r.tool_calls), (1, 0))
        since = utcnow() - dt.timedelta(days=365)
        self.assertEqual([m.content for m in await st.recent_messages("dev-1", 10, since)], ["новое"])
        r = await st.purge(history_days=7, audit_days=5)
        self.assertEqual(r.tool_calls, 1)
        self.assertEqual([c.call_id for c in await st.recent_tool_calls()], ["c2"])
        # сессии старше обоих сроков удаляются вместе с сообщениями
        r = await st.purge(history_days=1, audit_days=1, now=utcnow() + dt.timedelta(days=3))
        self.assertGreaterEqual(r.sessions, 2)

    async def test_delete_history(self) -> None:
        await self.store.add_message("dev-1", "s-1", "user", "a")
        await self.store.add_message("dev-2", "s-2", "user", "b")
        self.assertEqual(await self.store.delete_history("dev-1"), 1)
        self.assertEqual(await self.store.delete_history(None), 1)

    async def test_memories_list_delete_isolation(self) -> None:
        st = self.store
        a = await st.add_memory("dev-1", "  Андрей любит чай  ", "предпочтения", "voice", "s-1")
        b = await st.add_memory("dev-1", "Кота зовут Барсик", "непонятно", "voice")
        c = await st.add_memory("dev-2", "Чужая запись", "другое", "voice")
        self.assertEqual(a.content, "Андрей любит чай")
        self.assertEqual(b.category, "другое")                    # неизвестная категория -> другое
        self.assertEqual([m.id for m in await st.list_memories("dev-1")], [a.id, b.id])
        self.assertEqual([m.id for m in await st.list_memories("dev-1", category="предпочтения")], [a.id])
        self.assertEqual(await st.delete_memories("dev-1", [c.id]), 0)   # чужую не удалить
        self.assertEqual(await st.delete_memories("dev-1", [a.id, b.id]), 2)
        self.assertEqual(await st.list_memories("dev-1"), [])
        self.assertEqual([m.id for m in await st.all_memories()], [c.id])
        self.assertEqual(await st.delete_memories(None, [c.id]), 1)
        with self.assertRaises(ValueError):
            await st.add_memory("dev-1", "   ", "другое", "voice")


class MemoryStoreTest(StoreContract, unittest.IsolatedAsyncioTestCase):
    async def make_store(self):
        return MemoryStore()


@unittest.skipUnless(PG_DSN, "VASYA_TEST_PG_DSN не задан — PostgreSQL-тесты пропущены")
class PgStoreTest(StoreContract, unittest.IsolatedAsyncioTestCase):
    async def make_store(self):
        from server.storage.pg import PgStore
        st = PgStore(PG_DSN)
        await st.start()
        await st._exec("TRUNCATE devices, sessions, messages, memories, tool_calls RESTART IDENTITY CASCADE")
        return st

    async def test_migrations_idempotent(self) -> None:
        from server.storage.pg import PgStore
        again = PgStore(PG_DSN)
        await again.start()             # повторный запуск не падает и не дублирует схему
        self.assertEqual(await again._val("SELECT count(*) FROM schema_version"), 1)
        await again.close()

    async def test_turn_rolls_back_on_second_row_error(self) -> None:
        from server.storage import StoreError
        with self.assertRaises(StoreError):
            await self.store.add_turn("dev-1", "s-1", "вопрос", "нельзя\x00в PostgreSQL")
        self.assertEqual(await self.store._val("SELECT count(*) FROM messages"), 0)

    async def test_bad_dsn(self) -> None:
        from server.storage import StoreError
        from server.storage.pg import PgStore
        st = PgStore("postgresql://nobody:wrong@127.0.0.1:1/x", timeout_s=1)
        with self.assertRaises(StoreError) as cm:
            await st.start()
        self.assertNotIn("wrong", str(cm.exception))     # пароль из DSN не в тексте ошибки


# --- контроллер: история и память в диалоге ------------------------------------------------------

MEMORY_RULES = [
    (("запомни",), "memory_save", {"text": "Андрей любит чай без сахара", "category": "предпочтения"}),
    (("пароль",), "memory_save", {"text": "пароль от вайфая кукуруза"}),
    (("забудь",), "memory_forget", {"query": "чай"}),
    (("сотри всё",), "memory_forget", {"all": True}),
    (("что помнишь",), "memory_list", {}),
]


class DialogStorageTest(unittest.IsolatedAsyncioTestCase):
    def make(self, texts: list[str], *, device: str = "dev-1", store=None, llm=None, **kw):
        self.store = store or getattr(self, "store", None) or MemoryStore()
        s = settings(**kw)
        reg = ToolRegistry(secrets_to_redact=("server-secret",))
        register_builtin(reg)
        if s.memory_enabled:
            register_memory_tools(reg, self.store)
        self.llm = llm or MockLlm(rules=MEMORY_RULES)
        t = FakeTransport()
        c = DialogController(SID, client_hello(), Providers(MockAsr(texts), self.llm, MockTts(0.06)),
                             s, t.send_text, t.send_bytes, tools=reg, device_id=device,
                             client_id="cli", store=self.store, redact_secrets=("server-secret",))
        self.addAsyncCleanup(c.close)
        return c, t

    async def ask(self, c: DialogController) -> None:
        await c.handle_text(listen("start", mode="manual"))
        for p in speech_packets(2):
            c.handle_audio(p)
        await c.handle_text(listen("stop"))
        await c.wait_idle()
        await c._history_io.flush()

    @staticmethod
    def spoken(t: FakeTransport) -> list[str]:
        return [d["text"] for d in t.texts if d.get("state") == "sentence_start"]

    async def test_history_disabled_nothing_saved(self) -> None:
        c, _ = self.make(["привет", "как дела"])
        await c.restore()
        await self.ask(c)
        await self.ask(c)
        self.assertEqual(len(self.llm.calls[-1]["history"]), 1)   # контекст сессии в памяти есть
        self.assertEqual(list(self.store.messages), [])           # а в хранилище — ничего
        self.assertIn(SID, self.store.sessions)                   # сессия/устройство учтены
        self.assertIsNone(self.llm.calls[-1]["memories"])          # память выключена — не передаётся

    async def test_history_saved_redacted_and_restored(self) -> None:
        c, _ = self.make(["привет", "мой пароль qwerty", "ключ server-secret и sk-abcdefghijklmnop1234"],
                         history_enabled=True)
        await c.restore()
        for _ in range(3):
            await self.ask(c)
        rows = [m for _, m in self.store.messages]
        self.assertEqual([m.role for m in rows], ["user", "assistant"] * 3)
        self.assertEqual(rows[0].content, "привет")
        self.assertEqual(rows[2].content, REDACTED_MESSAGE)
        self.assertEqual(rows[4].content, "ключ *** и ***")
        self.assertNotIn("qwerty", json.dumps([dataclasses.asdict(m) for m in rows], default=str,
                                              ensure_ascii=False))
        await c.close()
        # новое подключение того же устройства: контекст восстановлен; другого — пуст
        c2, _ = self.make(["продолжим"], history_enabled=True)
        await c2.restore()
        await self.ask(c2)
        self.assertEqual([t.user for t in self.llm.calls[-1]["history"]],
                         ["привет", REDACTED_MESSAGE, "ключ *** и ***"])
        c3, _ = self.make(["кто я"], device="dev-2", history_enabled=True)
        await c3.restore()
        await self.ask(c3)
        self.assertEqual(self.llm.calls[-1]["history"], [])

    async def test_restore_limits(self) -> None:
        self.store = MemoryStore()
        await self.store.open_session("dev-1", "cli", "old")
        old = utcnow() - dt.timedelta(hours=30)
        await self.store.add_message("dev-1", "old", "user", "вчерашнее", at=old)
        await self.store.add_message("dev-1", "old", "assistant", "ответ", at=old)
        for i in range(12):
            await self.store.add_message("dev-1", "old", "user" if i % 2 == 0 else "assistant", f"m{i}")
        c, _ = self.make(["x"], history_enabled=True, history_restore_messages=6)
        await c.restore()
        self.assertEqual([t.user for t in c._history], ["m6", "m8", "m10"])

    async def test_first_llm_waits_for_inflight_context(self) -> None:
        c, _ = self.make(["продолжим"], history_enabled=True)
        await self.store.add_turn("dev-1", "old", "прошлое", "ответ")
        started, resume = asyncio.Event(), asyncio.Event()
        read = self.store.recent_messages

        async def delayed(*args):
            started.set()
            await resume.wait()
            return await read(*args)

        self.store.recent_messages = delayed
        c.start()
        await asyncio.wait_for(started.wait(), 1)
        await c.handle_text(listen("start", mode="manual"))
        for packet in speech_packets(2):
            c.handle_audio(packet)
        await c.handle_text(listen("stop"))
        self.assertFalse(self.llm.calls)
        resume.set()
        await asyncio.wait_for(c.wait_idle(), 1)
        self.assertEqual([t.user for t in self.llm.calls[0]["history"]], ["прошлое"])

    async def test_context_char_budget(self) -> None:
        llm = MockLlm(reply=Reply("neutral", ["а" * 300]), rules=[])
        c, _ = self.make(["б" * 400] * 5, llm=llm, llm_history_chars=1500)
        for _ in range(5):
            await self.ask(c)
        self.assertEqual(len(llm.calls[-1]["history"]), 2)        # 2 × 700 ≤ 1500 < 3 × 700

    async def test_memory_save_needs_confirmation(self) -> None:
        c, t = self.make(["Вася, запомни что я люблю чай", "нет",
                          "Вася, запомни что я люблю чай", "да", "что помнишь"], memory_enabled=True)
        await self.ask(c)
        self.assertEqual(self.spoken(t)[-1],
                         "Запомнить: «Андрей любит чай без сахара»? Скажи «да» или «нет».")
        self.assertEqual(self.store.memories, {})                 # до согласия — ничего
        await self.ask(c)                                          # «нет»
        self.assertEqual(self.store.memories, {})
        await self.ask(c)
        await self.ask(c)                                          # «да»
        items = list(self.store.memories.values())
        self.assertEqual([(m.content, m.category, m.source, m.device_id) for m in items],
                         [("Андрей любит чай без сахара", "предпочтения", "voice", "dev-1")])
        await self.ask(c)                                          # память видна LLM и через memory_list
        self.assertEqual(len(self.llm.calls[-1]["memories"]), 1)
        self.assertIn("Андрей любит чай без сахара", self.llm.calls[-1]["memories"][0])
        listed = json.loads(self.llm.calls[-1]["results"][0].content)
        self.assertEqual(listed["items"][0]["text"], "Андрей любит чай без сахара")

    async def test_memory_duplicate_refused(self) -> None:
        self.store = MemoryStore()
        await self.store.add_memory("dev-1", "андрей любит  чай без сахара.", "предпочтения", "voice")
        c, _ = self.make(["запомни про чай"], memory_enabled=True)
        await self.ask(c)
        self.assertIsNone(c._pending)                              # без вопроса
        self.assertEqual(len(self.store.memories), 1)
        self.assertEqual(c.tools.audit[-1].error_code, "duplicate")

    async def test_memory_secret_refused_without_question(self) -> None:
        c, t = self.make(["мой пароль от вайфая — сохрани"], memory_enabled=True)
        await self.ask(c)
        self.assertEqual(self.store.memories, {})
        self.assertIsNone(c._pending)
        self.assertIn("Не вышло", self.spoken(t)[-1])
        self.assertEqual(c.tools.audit[-1].error_code, "secret_refused")

    async def test_memory_forget_with_confirmation_and_isolation(self) -> None:
        self.store = MemoryStore()
        await self.store.add_memory("dev-1", "Андрей любит чай", "предпочтения", "voice")
        await self.store.add_memory("dev-1", "Чайник на кухне", "дом", "voice")
        await self.store.add_memory("dev-1", "Кота зовут Барсик", "дом", "voice")
        await self.store.add_memory("dev-2", "Чужой чай", "другое", "voice")
        c, t = self.make(["забудь про чай", "да", "сотри всё", "нет"], memory_enabled=True)
        await self.ask(c)
        self.assertEqual(self.spoken(t)[-1], "Удалить из памяти 2 записей: «Андрей любит чай», "
                                             "«Чайник на кухне»? Скажи «да» или «нет».")
        self.assertEqual(len(self.store.memories), 4)
        await self.ask(c)
        self.assertEqual(sorted(m.content for m in self.store.memories.values()),
                         ["Кота зовут Барсик", "Чужой чай"])
        await self.ask(c)
        # «все» — только записи своего устройства; одна запись — названа целиком
        self.assertEqual(self.spoken(t)[-1],
                         "Удалить из памяти: «Кота зовут Барсик»? Скажи «да» или «нет».")
        await self.ask(c)                                          # «нет» — ничего не удалено
        self.assertEqual(len(self.store.memories), 2)

    async def test_memory_tools_hidden_when_disabled(self) -> None:
        c, _ = self.make(["запомни что я люблю чай"])
        await self.ask(c)
        self.assertNotIn("memory_save", self.llm.calls[0]["tools"])
        self.assertEqual(self.store.memories, {})

    async def test_no_raw_audio_persisted(self) -> None:
        c, _ = self.make(["привет", "запомни", "да"], history_enabled=True, memory_enabled=True)
        await c.restore()
        for _ in range(3):
            await self.ask(c)
        self.assertEqual(len(c._pcm), 0)
        dump = [*self.store.messages, *self.store.memories.values(), *self.store.tool_calls,
                *self.store.sessions.values(), *self.store.devices.values()]

        def walk(v) -> None:
            self.assertNotIsInstance(v, (bytes, bytearray, memoryview))
            if dataclasses.is_dataclass(v):
                for f in dataclasses.fields(v):
                    walk(getattr(v, f.name))
            elif isinstance(v, dict):
                for x in v.values():
                    walk(x)
            elif isinstance(v, (list, tuple)):
                for x in v:
                    walk(x)
        walk(dump)
        self.assertTrue(self.store.messages and self.store.memories)


# --- приложение: аудит в БД, API памяти и истории -------------------------------------------------

class AppStorageTest(unittest.TestCase):
    def client(self, store: MemoryStore, **kw) -> TestClient:
        app = create_app(settings(**kw), Providers(MockAsr("Вася, который час"), MockLlm(), MockTts(0.06)),
                         session_id_factory=lambda: "sess-0001", store=store)
        c = TestClient(app)
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        return c

    def test_tool_audit_persisted_and_api(self) -> None:
        store = MemoryStore()
        c = self.client(store, memory_enabled=True)
        auth = {"Authorization": f"Bearer {TOKEN}"}
        with c.websocket_connect(WS_PATH, headers=headers()) as ws:
            ws.send_text(json.dumps(hello_dict()))
            ws.receive_json()
            ws.send_text(listen("start", mode="manual", session_id="sess-0001"))
            for p in speech_packets(2):
                ws.send_bytes(p)
            ws.send_text(listen("stop", session_id="sess-0001"))
            while True:
                m = ws.receive()
                if m.get("text") and json.loads(m["text"]).get("state") == "stop":
                    break
        for _ in range(50):
            if store.tool_calls:
                break
            import time
            time.sleep(0.02)
        (device, rec), = list(store.tool_calls)
        self.assertEqual((device, rec.tool, rec.status, rec.request_id),
                         ("dev-1", "get_time", "ok", "sess-0001/1"))
        self.assertIn("memory_save", c.get("/api/v1/status", headers=auth).json()["tools"])
        self.assertTrue(c.get("/health/ready").json()["checks"]["storage"])
        # API памяти: только с токеном; удаление по id; история стирается
        asyncio.run(store.add_memory("dev-1", "Андрей любит чай", "предпочтения", "voice"))
        self.assertEqual(c.get("/api/v1/memories").status_code, 401)
        items = c.get("/api/v1/memories", headers=auth).json()["items"]
        self.assertEqual([i["text"] for i in items], ["Андрей любит чай"])
        self.assertEqual(c.delete(f"/api/v1/memories/{items[0]['id']}", headers=auth).json(),
                         {"deleted": 1})
        self.assertEqual(c.delete(f"/api/v1/memories/{items[0]['id']}", headers=auth).status_code, 404)
        self.assertEqual(c.delete("/api/v1/history", headers=auth).json(), {"deleted": 0})

    def test_memory_tools_not_registered_by_default(self) -> None:
        c = self.client(MemoryStore())
        tools = c.get("/api/v1/status", headers={"Authorization": f"Bearer {TOKEN}"}).json()["tools"]
        self.assertFalse([t for t in tools if t.startswith("memory_")])


if __name__ == "__main__":
    unittest.main()
