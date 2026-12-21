"""Инструменты долговременной памяти (ТЗ server/09). Регистрируются, только если память включена.

* memory_save — только после явного «да» пользователя: вопрос с самим текстом записи. Секреты
  (пароли, коды, ключи, данные карт) отклоняются ещё до вопроса.
* memory_list — чтение своих записей (устройство сессии; чужие не видны).
* memory_forget — удаление по номеру, по словам или всех: всегда с подтверждением, в вопросе —
  что именно будет удалено (неоднозначное удаление видно пользователю до выполнения).
Источник записи (source) ставит сервер, а не LLM.
"""

from __future__ import annotations

import re
from typing import Any

from ..services.secrets_filter import find_secret
from ..storage import MEMORY_CATEGORIES, MemoryItem, Store, StoreError
from .registry import Tool, ToolContext, ToolFailure, ToolRegistry

MAX_LIST = 30
MAX_SPOKEN = 3          # сколько записей зачитать в вопросе об удалении


def _stems(text: str) -> list[str]:
    return [w[:5] for w in re.findall(r"[а-яёa-z0-9]+", text.lower()) if len(w) >= 3]


def matches(item: MemoryItem, query: str) -> bool:
    """Все значимые слова запроса (по основе из 5 букв) есть в записи."""
    stems = _stems(query)
    content = item.content.lower()
    return bool(stems) and all(s in content for s in stems)


def register_memory_tools(registry: ToolRegistry, store: Store) -> None:
    def device(ctx: ToolContext) -> str:
        if not ctx.device_id:
            raise ToolFailure("no_device", "Память доступна только устройству с идентификатором")
        return ctx.device_id

    async def guarded(coro):
        try:
            return await coro
        except StoreError:
            raise ToolFailure("storage_unavailable", "Хранилище памяти недоступно") from None

    # --- сохранить ----------------------------------------------------------------------------

    def check_save(args: dict[str, Any]) -> str:
        text = args["text"].strip()
        if len(text) < 3:
            raise ToolFailure("empty", "Нечего запоминать")
        reason = find_secret(text)
        if reason:
            raise ToolFailure("secret_refused",
                              f"Не сохраняю: {reason}. Пароли, коды, ключи и данные карт не запоминаю.")
        return text

    async def check_duplicate(text: str, ctx: ToolContext) -> None:
        key = " ".join(text.lower().split()).rstrip(".!")
        for m in await guarded(store.list_memories(device(ctx), 1000)):
            if " ".join(m.content.lower().split()).rstrip(".!") == key:
                raise ToolFailure("duplicate", f"Уже записано под номером {m.id}")

    async def save_prepare(args: dict[str, Any], ctx: ToolContext) -> str:
        text = check_save(args)
        await check_duplicate(text, ctx)
        return f"Запомнить: «{text}»?"

    async def save(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
        text = check_save(args)            # повторно: защита, даже если вызов пришёл в обход prepare
        await check_duplicate(text, ctx)
        item = await guarded(store.add_memory(device(ctx), text, args.get("category", "другое"),
                                              "voice", ctx.session_id))
        return {"saved": True, "id": item.id}

    registry.register(Tool(
        "memory_save",
        "Сохранить факт в долговременную память — ТОЛЬКО если пользователь прямо попросил запомнить. "
        "Сервер сам спросит подтверждение. Пароли, коды, ключи и данные карт не сохраняются.",
        {"type": "object", "additionalProperties": False, "required": ["text"],
         "properties": {"text": {"type": "string", "maxLength": 300,
                                 "description": "что запомнить, коротко, от третьего лица"},
                        "category": {"type": "string", "enum": list(MEMORY_CATEGORIES)}}},
        save, read_only=False, requires_confirmation=True, idempotent=False, timeout_s=5.0,
        audit_category="memory", prepare=save_prepare))

    # --- список -------------------------------------------------------------------------------

    async def list_(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
        items = await guarded(store.list_memories(device(ctx), MAX_LIST + 1, args.get("category")))
        return {"count": min(len(items), MAX_LIST), "more": len(items) > MAX_LIST,
                "items": [m.for_llm() for m in items[:MAX_LIST]]}

    registry.register(Tool(
        "memory_list", "Что сохранено в долговременной памяти (номер, дата, категория, текст).",
        {"type": "object", "additionalProperties": False,
         "properties": {"category": {"type": "string", "enum": list(MEMORY_CATEGORIES)}}},
        list_, read_only=True, timeout_s=5.0, audit_category="memory"))

    # --- удалить ------------------------------------------------------------------------------

    async def resolve(args: dict[str, Any], ctx: ToolContext) -> list[MemoryItem]:
        given = [k for k in ("memory_id", "query", "all") if args.get(k) not in (None, False, "")]
        if len(given) != 1:
            raise ToolFailure("ambiguous", "Укажи ровно одно: номер записи, слова из неё или all")
        items = await guarded(store.list_memories(device(ctx), 1000))
        if "memory_id" in given:
            found = [m for m in items if m.id == args["memory_id"]]
        elif "query" in given:
            found = [m for m in items if matches(m, args["query"])]
        else:
            found = items
        if not found:
            raise ToolFailure("not_found", "Таких записей в памяти нет")
        return found

    async def forget_prepare(args: dict[str, Any], ctx: ToolContext) -> str:
        found = await resolve(args, ctx)
        if len(found) == 1:
            return f"Удалить из памяти: «{found[0].content}»?"
        shown = ", ".join(f"«{m.content}»" for m in found[:MAX_SPOKEN])
        more = f" и ещё {len(found) - MAX_SPOKEN}" if len(found) > MAX_SPOKEN else ""
        return f"Удалить из памяти {len(found)} записей: {shown}{more}?"

    async def forget(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
        found = await resolve(args, ctx)
        n = await guarded(store.delete_memories(device(ctx), [m.id for m in found]))
        return {"deleted": n}

    registry.register(Tool(
        "memory_forget",
        "Удалить записи долговременной памяти: по номеру (memory_id), по словам из записи (query) "
        "или все (all=true). Сервер сам спросит подтверждение, назвав, что удаляется.",
        {"type": "object", "additionalProperties": False,
         "properties": {"memory_id": {"type": "integer", "minimum": 1},
                        "query": {"type": "string", "maxLength": 100},
                        "all": {"type": "boolean"}}},
        forget, read_only=False, requires_confirmation=True, idempotent=True, timeout_s=5.0,
        audit_category="memory", prepare=forget_prepare))
