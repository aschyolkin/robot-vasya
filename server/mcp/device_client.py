"""MCP-клиент сервера к приставке (ТЗ server/06 «Device MCP», upstream docs/mcp-protocol.md).

После server hello, если клиент заявил features.mcp=true: initialize → tools/list. Инструменты
устройства принимаются только из белого списка protocol.mcp.DEVICE_TOOLS, а их описания и схемы
берутся **из нашего** списка, а не из ответа устройства: текст от устройства в промпт LLM не
попадает. Ответы сверяются по id; чужой id — warning и игнор (ожидающий запрос дождётся таймаута).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable

from protocol import ProtocolError
from protocol.mcp import (DEVICE_TOOLS, MAX_RPC_ID, McpError, RpcResponse, parse_rpc, request,
                          validate_tool_call)

log = logging.getLogger(__name__)

SendPayload = Callable[[dict[str, Any]], Awaitable[None]]
MAX_PENDING = 8
MAX_LIST_PAGES = 5
MAX_RESULT_CHARS = 1000


class McpCallError(Exception):
    """Нормализованная ошибка вызова: code — короткий код, message — текст для LLM/лога."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


class DeviceMcpClient:
    def __init__(self, send: SendPayload, *, timeout_s: float = 5.0) -> None:
        self._send = send
        self.timeout_s = timeout_s
        self._next_id = 1
        self._pending: dict[int, asyncio.Future] = {}
        self.tools: frozenset[str] = frozenset()   # MCP-имена из белого списка, которые есть на устройстве
        self.server_info: dict[str, Any] = {}
        self.ready = False
        self.closed = False
        self.stats = {"requests": 0, "timeouts": 0, "mismatched": 0, "errors": 0}

    async def start(self) -> None:
        """initialize + tools/list. McpCallError — устройство без инструментов."""
        init = await self.request("initialize", {"capabilities": {}})
        if not isinstance(init, dict):
            raise McpCallError("bad_response", "initialize: ответ не объект")
        info = init.get("serverInfo")
        if isinstance(info, dict):
            self.server_info = {k: str(v)[:64] for k, v in info.items() if k in ("name", "version")}
        found: set[str] = set()
        cursor = ""
        for _ in range(MAX_LIST_PAGES):
            res = await self.request("tools/list", {"cursor": cursor, "withUserTools": False})
            tools = res.get("tools") if isinstance(res, dict) else None
            if not isinstance(tools, list):
                raise McpCallError("bad_response", "tools/list: нет списка tools")
            for t in tools:
                name = t.get("name") if isinstance(t, dict) else None
                if name in DEVICE_TOOLS:
                    found.add(name)
                elif isinstance(name, str):
                    log.warning("MCP: устройство предлагает инструмент вне белого списка %r — "
                                "не используем", name[:64])
            cursor = res.get("nextCursor") or ""
            if not isinstance(cursor, str) or not cursor:
                break
        self.tools = frozenset(found)
        self.ready = True
        log.info("MCP устройства: %s, инструменты: %s", self.server_info.get("name", "?"),
                 ", ".join(sorted(self.tools)) or "нет")

    async def request(self, method: str, params: dict[str, Any]) -> Any:
        if self.closed:
            raise McpCallError("device_unavailable", "Устройство отключено")
        if len(self._pending) >= MAX_PENDING:
            raise McpCallError("busy", "Слишком много запросов к устройству")
        rid = self._next_id
        self._next_id = 1 if self._next_id >= MAX_RPC_ID else self._next_id + 1
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        self.stats["requests"] += 1
        try:
            await self._send(request(rid, method, params))
            resp: RpcResponse = await asyncio.wait_for(fut, self.timeout_s)
        except asyncio.TimeoutError:
            self.stats["timeouts"] += 1
            raise McpCallError("timeout", "Устройство не ответило вовремя") from None
        finally:
            self._pending.pop(rid, None)
        if resp.error is not None:
            self.stats["errors"] += 1
            raise McpCallError("device_error",
                               f"Устройство: {str(resp.error.get('message', ''))[:200]}")
        return resp.result

    def handle(self, payload: Any) -> None:
        """Сообщение type=mcp от устройства."""
        if not isinstance(payload, dict):
            log.warning("MCP: payload не объект — игнор")
            return
        try:
            msg = parse_rpc(payload)
        except ProtocolError as exc:
            log.warning("MCP: некорректный ответ устройства: %s", exc)
            return
        if not isinstance(msg, RpcResponse):
            # устройство не должно слать запросы серверу (upstream тоже не шлёт)
            log.warning("MCP: запрос/уведомление от устройства %r — игнор",
                        getattr(msg, "method", "?")[:64])
            return
        fut = self._pending.get(msg.id)
        if fut is None or fut.done():
            self.stats["mismatched"] += 1
            log.warning("MCP: ответ с неожиданным id %d — игнор", msg.id)
            return
        fut.set_result(msg)

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> str:
        if name not in self.tools:
            raise McpCallError("unknown_tool", "На устройстве нет такого инструмента")
        try:
            args = validate_tool_call(name, arguments)
        except McpError as exc:
            raise McpCallError("invalid_arguments", exc.message) from None
        res = await self.request("tools/call", {"name": name, "arguments": args})
        content = res.get("content") if isinstance(res, dict) else None
        if not isinstance(content, list):
            raise McpCallError("bad_response", "tools/call: нет content")
        texts = [c["text"] for c in content
                 if isinstance(c, dict) and c.get("type") == "text" and isinstance(c.get("text"), str)]
        text = "\n".join(texts)[:MAX_RESULT_CHARS]
        if res.get("isError") is True:
            raise McpCallError("device_error", f"Устройство: {text[:200]}")
        return text

    def close(self) -> None:
        self.closed = True
        self.ready = False
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(McpCallError("device_unavailable", "Устройство отключено"))
        self._pending.clear()

