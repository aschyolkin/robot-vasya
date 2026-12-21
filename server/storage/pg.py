"""PostgreSQL-хранилище (asyncpg): VASYA_DB_DSN. Схема — миграции ниже, применяются при старте
под advisory lock (несколько процессов не накатят дважды).

DSN — секрет (пароль): только env/secrets, в лог не пишется. Ошибки наружу — StoreError без SQL и
данных. Все запросы параметризованы; таймауты — на соединение и на команду.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from typing import Any

import asyncpg

from .base import (MemoryItem, Message, PurgeResult, StoreError, ToolCallRecord, check_memory,
                   check_message)

log = logging.getLogger(__name__)

LOCK_ID = 0x7661737961          # "vasya"
MIGRATIONS: list[tuple[int, str]] = [
    (1, """
CREATE TABLE devices (
    device_id   text PRIMARY KEY CHECK (length(device_id) <= 128),
    client_id   text NOT NULL DEFAULT '' CHECK (length(client_id) <= 128),
    first_seen  timestamptz NOT NULL DEFAULT now(),
    last_seen   timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE sessions (
    session_id  text PRIMARY KEY CHECK (length(session_id) <= 64),
    device_id   text NOT NULL REFERENCES devices ON DELETE CASCADE,
    started_at  timestamptz NOT NULL DEFAULT now(),
    ended_at    timestamptz
);
CREATE INDEX sessions_started ON sessions (started_at);
CREATE TABLE messages (
    id          bigserial PRIMARY KEY,
    session_id  text NOT NULL REFERENCES sessions ON DELETE CASCADE,
    device_id   text NOT NULL REFERENCES devices ON DELETE CASCADE,
    role        text NOT NULL CHECK (role IN ('user', 'assistant', 'tool')),
    content     text NOT NULL CHECK (length(content) <= 2000),
    meta        jsonb NOT NULL DEFAULT '{}',
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX messages_device_time ON messages (device_id, created_at DESC);
CREATE INDEX messages_time ON messages (created_at);
CREATE TABLE memories (
    id          bigserial PRIMARY KEY,
    device_id   text NOT NULL REFERENCES devices ON DELETE CASCADE,
    content     text NOT NULL CHECK (length(content) BETWEEN 1 AND 300),
    category    text NOT NULL,
    source      text NOT NULL,
    session_id  text,
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX memories_device ON memories (device_id, id);
CREATE TABLE tool_calls (
    id              bigserial PRIMARY KEY,
    session_id      text NOT NULL,
    device_id       text,
    request_id      text NOT NULL,
    call_id         text NOT NULL,
    tool            text NOT NULL,
    category        text NOT NULL,
    read_only       boolean NOT NULL,
    status          text NOT NULL,
    error_code      text,
    duration_ms     integer NOT NULL,
    arg_keys        text[] NOT NULL DEFAULT '{}',
    confirmation_id text,
    created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX tool_calls_time ON tool_calls (created_at);
"""),
]


class PgStore:
    name = "postgres"

    def __init__(self, dsn: str, *, min_size: int = 1, max_size: int = 4,
                 timeout_s: float = 5.0) -> None:
        self._dsn = dsn
        self._sizes = (min_size, max_size)
        self._timeout = timeout_s
        self._pool: asyncpg.Pool | None = None

    # --- жизненный цикл -------------------------------------------------------------------------

    async def start(self) -> None:
        try:
            self._pool = await asyncpg.create_pool(
                self._dsn, min_size=self._sizes[0], max_size=self._sizes[1],
                timeout=self._timeout, command_timeout=self._timeout,
                server_settings={"application_name": "vasya", "timezone": "UTC"})
            async with self._pool.acquire() as con:
                await self._migrate(con)
        except (OSError, asyncpg.PostgresError, TimeoutError) as exc:
            await self.close()
            raise StoreError(f"PostgreSQL недоступен: {exc.__class__.__name__}") from None

    async def _migrate(self, con: asyncpg.Connection) -> None:
        async with con.transaction():
            await con.execute("SELECT pg_advisory_xact_lock($1)", LOCK_ID)
            await con.execute("CREATE TABLE IF NOT EXISTS schema_version ("
                              "version integer PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())")
            done = {r["version"] for r in await con.fetch("SELECT version FROM schema_version")}
            for version, sql in MIGRATIONS:
                if version not in done:
                    await con.execute(sql)
                    await con.execute("INSERT INTO schema_version (version) VALUES ($1)", version)
                    log.info("PostgreSQL: применена миграция %d", version)

    async def close(self) -> None:
        pool, self._pool = self._pool, None
        if pool is not None:
            await pool.close()

    async def ready(self) -> bool:
        try:
            await self._val("SELECT 1")
        except StoreError:
            return False
        return True

    # --- запросы ----------------------------------------------------------------------------------

    def _p(self) -> asyncpg.Pool:
        if self._pool is None:
            raise StoreError("хранилище не запущено")
        return self._pool

    async def _exec(self, sql: str, *args: Any) -> str:
        try:
            return await self._p().execute(sql, *args)
        except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError, TimeoutError) as exc:
            raise StoreError(exc.__class__.__name__) from None

    async def _fetch(self, sql: str, *args: Any) -> list[asyncpg.Record]:
        try:
            return await self._p().fetch(sql, *args)
        except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError, TimeoutError) as exc:
            raise StoreError(exc.__class__.__name__) from None

    async def _val(self, sql: str, *args: Any) -> Any:
        try:
            return await self._p().fetchval(sql, *args)
        except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError, TimeoutError) as exc:
            raise StoreError(exc.__class__.__name__) from None

    @staticmethod
    def _count(status: str) -> int:
        try:
            return int(status.rsplit(" ", 1)[-1])
        except ValueError:
            return 0

    # --- устройства и сессии ------------------------------------------------------------------------

    async def open_session(self, device_id: str, client_id: str, session_id: str) -> None:
        await self._exec(
            "WITH d AS (INSERT INTO devices (device_id, client_id) VALUES ($1, $2) "
            "ON CONFLICT (device_id) DO UPDATE SET client_id = $2, last_seen = now() RETURNING 1) "
            "INSERT INTO sessions (session_id, device_id) SELECT $3, $1 FROM d "
            "ON CONFLICT (session_id) DO NOTHING",
            device_id[:128], client_id[:128], session_id[:64])

    async def close_session(self, session_id: str) -> None:
        await self._exec("UPDATE sessions SET ended_at = now() WHERE session_id = $1", session_id)

    # --- история ------------------------------------------------------------------------------------

    async def add_turn(self, device_id: str, session_id: str, user: str, answer: str,
                       meta: dict[str, Any] | None = None) -> None:
        if answer == "":
            await self.add_message(device_id, session_id, "user", user, meta)
            return
        # Один INSERT выполняется в одной транзакции, с общим now() и порядком по id.
        await self._exec(
            "INSERT INTO messages (session_id, device_id, role, content, meta) "
            "VALUES ($1, $2, 'user', $3, '{}'), ($1, $2, 'assistant', $4, $5::jsonb)",
            session_id, device_id, check_message("user", user), check_message("assistant", answer),
            json.dumps(meta or {}, ensure_ascii=False))

    async def add_message(self, device_id: str, session_id: str, role: str, content: str,
                          meta: dict[str, Any] | None = None, *,
                          at: dt.datetime | None = None) -> None:
        content = check_message(role, content)
        await self._exec(
            "INSERT INTO messages (session_id, device_id, role, content, meta, created_at) "
            "VALUES ($1, $2, $3, $4, $5::jsonb, coalesce($6, now()))",
            session_id, device_id, role, content, json.dumps(meta or {}, ensure_ascii=False), at)

    async def recent_messages(self, device_id: str, limit: int,
                              since: dt.datetime) -> list[Message]:
        if limit <= 0:
            return []
        rows = await self._fetch(
            "SELECT session_id, role, content, meta, created_at FROM ("
            " SELECT * FROM messages WHERE device_id = $1 AND created_at >= $2"
            " ORDER BY created_at DESC, id DESC LIMIT $3) t ORDER BY created_at, id",
            device_id, since, limit)
        return [Message(r["session_id"], r["role"], r["content"], r["created_at"],
                        json.loads(r["meta"]) if r["meta"] else {}) for r in rows]

    async def delete_history(self, device_id: str | None = None) -> int:
        if device_id is None:
            return self._count(await self._exec("DELETE FROM messages"))
        return self._count(await self._exec("DELETE FROM messages WHERE device_id = $1", device_id))

    # --- память ---------------------------------------------------------------------------------------

    @staticmethod
    def _memory(r: asyncpg.Record) -> MemoryItem:
        return MemoryItem(r["id"], r["device_id"], r["content"], r["category"], r["source"],
                          r["created_at"], r["session_id"])

    async def add_memory(self, device_id: str, content: str, category: str, source: str,
                         session_id: str | None = None) -> MemoryItem:
        content, category = check_memory(content, category)
        rows = await self._fetch(
            "INSERT INTO memories (device_id, content, category, source, session_id) "
            "VALUES ($1, $2, $3, $4, $5) RETURNING *", device_id, content, category, source,
            session_id)
        return self._memory(rows[0])

    async def list_memories(self, device_id: str, limit: int = 50,
                            category: str | None = None) -> list[MemoryItem]:
        rows = await self._fetch(
            "SELECT * FROM memories WHERE device_id = $1 AND ($2::text IS NULL OR category = $2) "
            "ORDER BY id LIMIT $3", device_id, category, limit)
        return [self._memory(r) for r in rows]

    async def all_memories(self, limit: int = 200) -> list[MemoryItem]:
        return [self._memory(r) for r in
                await self._fetch("SELECT * FROM memories ORDER BY id LIMIT $1", limit)]

    async def delete_memories(self, device_id: str | None, ids: list[int]) -> int:
        if not ids:
            return 0
        return self._count(await self._exec(
            "DELETE FROM memories WHERE id = ANY($1::bigint[]) AND ($2::text IS NULL OR device_id = $2)",
            ids, device_id))

    # --- аудит ------------------------------------------------------------------------------------------

    async def add_tool_call(self, device_id: str | None, rec: ToolCallRecord) -> int:
        return await self._val(
            "INSERT INTO tool_calls (session_id, device_id, request_id, call_id, tool, category, "
            "read_only, status, error_code, duration_ms, arg_keys, confirmation_id, created_at) "
            "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13) RETURNING id",
            rec.session_id, device_id, rec.request_id, rec.call_id, rec.tool, rec.category,
            rec.read_only, rec.status, rec.error_code, rec.duration_ms, list(rec.arg_keys),
            rec.confirmation_id, rec.created_at)

    async def finish_tool_call(self, key: int, status: str, error_code: str | None,
                               duration_ms: int) -> None:
        result = await self._exec(
            "UPDATE tool_calls SET status = $2, error_code = $3, duration_ms = $4 "
            "WHERE id = $1 AND status = 'started'", key, status, error_code, duration_ms)
        if self._count(result) != 1:
            raise StoreError("нет начатого действия")

    async def recent_tool_calls(self, limit: int = 50) -> list[ToolCallRecord]:
        rows = await self._fetch("SELECT * FROM (SELECT * FROM tool_calls ORDER BY id DESC LIMIT $1) t "
                                 "ORDER BY id", limit)
        return [ToolCallRecord(r["session_id"], r["request_id"], r["call_id"], r["tool"],
                               r["category"], r["read_only"], r["status"], r["error_code"],
                               r["duration_ms"], tuple(r["arg_keys"]), r["confirmation_id"],
                               r["created_at"]) for r in rows]

    # --- хранение ----------------------------------------------------------------------------------------

    async def purge(self, *, history_days: int, audit_days: int,
                    now: dt.datetime | None = None) -> PurgeResult:
        now_sql = "coalesce($2::timestamptz, now())"
        msgs = await self._exec(f"DELETE FROM messages WHERE created_at < {now_sql} - make_interval(days => $1)",
                                history_days, now)
        calls = await self._exec(f"DELETE FROM tool_calls WHERE created_at < {now_sql} - make_interval(days => $1)",
                                 audit_days, now)
        sess = await self._exec(f"DELETE FROM sessions WHERE started_at < {now_sql} - make_interval(days => $1)",
                                max(history_days, audit_days), now)
        return PurgeResult(self._count(msgs), self._count(calls), self._count(sess))
