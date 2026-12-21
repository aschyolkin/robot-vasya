"""MCP поверх XiaoZhi: JSON-RPC 2.0 внутри {"type":"mcp","payload":{...}}.

Сервер — MCP-клиент, приставка — MCP-сервер с белым списком безопасных инструментов
(имена как в upstream, см. UPSTREAM.md). Поведение при ошибках повторяет upstream mcp_server.cc.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Union

from .codec import ProtocolError

log = logging.getLogger(__name__)

JSONRPC = "2.0"
MCP_PROTOCOL_VERSION = "2024-11-05"

INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602   # в т.ч. неизвестный инструмент (так в коде upstream)
INTERNAL_ERROR = -32603

MAX_RPC_ID = 2**31 - 1


# --- разбор ---------------------------------------------------------------------------------

@dataclass(frozen=True)
class RpcRequest:
    id: int
    method: str
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RpcNotification:
    method: str
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RpcResponse:
    id: int
    result: Any = None
    error: dict[str, Any] | None = None


RpcMessage = Union[RpcRequest, RpcNotification, RpcResponse]


def parse_rpc(payload: dict[str, Any]) -> RpcMessage:
    """Проверить JSON-RPC 2.0 payload. ProtocolError — сообщение отбросить без ответа."""
    if payload.get("jsonrpc") != JSONRPC:
        raise ProtocolError("jsonrpc должен быть 2.0")
    method = payload.get("method")
    rid = payload.get("id")
    if method is not None:
        if not isinstance(method, str) or not method:
            raise ProtocolError("неверный method")
        params = payload.get("params", {})
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise ProtocolError("params должен быть объектом")
        if rid is None or method.startswith("notifications/"):
            return RpcNotification(method, params)
        return RpcRequest(_rpc_id(rid), method, params)
    has_result, has_error = "result" in payload, "error" in payload
    if has_result == has_error:
        raise ProtocolError("ответ должен содержать ровно одно из result/error")
    if has_error:
        err = payload["error"]
        if not (isinstance(err, dict) and isinstance(err.get("code"), int)
                and isinstance(err.get("message"), str)):
            raise ProtocolError("неверный объект error")
        return RpcResponse(_rpc_id(rid), error=err)
    return RpcResponse(_rpc_id(rid), result=payload["result"])


def _rpc_id(rid: Any) -> int:
    # upstream отбрасывает запросы с нечисловым id; используем только целые
    if not isinstance(rid, int) or isinstance(rid, bool) or not 0 <= rid <= MAX_RPC_ID:
        raise ProtocolError("id должен быть целым 0..2^31-1")
    return rid


# --- сборка ---------------------------------------------------------------------------------

def request(rid: int, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    d: dict[str, Any] = {"jsonrpc": JSONRPC, "method": method, "id": rid}
    if params is not None:
        d["params"] = params
    return d


def notification(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    d: dict[str, Any] = {"jsonrpc": JSONRPC, "method": method}
    if params is not None:
        d["params"] = params
    return d


def result(rid: int, value: Any) -> dict[str, Any]:
    return {"jsonrpc": JSONRPC, "id": rid, "result": value}


def error(rid: int, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": JSONRPC, "id": rid, "error": {"code": code, "message": message}}


def tool_text_result(text: str, is_error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


# --- инструменты устройства ---------------------------------------------------------------

@dataclass(frozen=True)
class IntArg:
    name: str
    minimum: int
    maximum: int


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args: tuple[IntArg, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        props = {a.name: {"type": "integer", "minimum": a.minimum, "maximum": a.maximum}
                 for a in self.args}
        schema: dict[str, Any] = {"type": "object", "properties": props}
        if self.args:
            schema["required"] = [a.name for a in self.args]
        return {"name": self.name, "description": self.description, "inputSchema": schema}


# Белый список. Никаких reboot/shell/файлов/SSH/скриншотов (ТЗ protocol §10).
DEVICE_TOOLS: dict[str, ToolSpec] = {t.name: t for t in (
    ToolSpec("self.get_device_status",
             "Текущее состояние робота: громкость, экран, сеть, состояние ассистента."),
    ToolSpec("self.audio_speaker.set_volume",
             "Установить громкость динамика (0–100). Если текущая неизвестна — сначала "
             "вызвать self.get_device_status.",
             (IntArg("volume", 0, 100),)),
    ToolSpec("self.screen.set_brightness", "Установить яркость экрана (0–100).",
             (IntArg("brightness", 0, 100),)),
)}


class McpError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def validate_tool_call(name: str, arguments: Any) -> dict[str, int]:
    """Проверить имя и аргументы по белому списку. McpError — вернуть JSON-RPC error."""
    spec = DEVICE_TOOLS.get(name)
    if spec is None:
        raise McpError(INVALID_PARAMS, f"Unknown tool: {name[:64]}")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise McpError(INVALID_PARAMS, "Invalid arguments: expected object")
    extra = set(arguments) - {a.name for a in spec.args}
    if extra:
        raise McpError(INVALID_PARAMS, f"Unexpected argument: {sorted(extra)[0][:32]}")
    out: dict[str, int] = {}
    for a in spec.args:
        if a.name not in arguments:
            raise McpError(INVALID_PARAMS, f"Missing required argument: {a.name}")
        v = arguments[a.name]
        if not isinstance(v, int) or isinstance(v, bool):
            raise McpError(INVALID_PARAMS, f"Invalid type for argument: {a.name}")
        if not a.minimum <= v <= a.maximum:
            raise McpError(INVALID_PARAMS, f"Argument {a.name} out of range")
        out[a.name] = v
    return out


ToolHandler = Callable[[dict[str, int]], Any]


class DeviceMcpServer:
    """MCP-сервер приставки. Регистрируются только инструменты из DEVICE_TOOLS.

    handle() принимает payload из сообщения type=mcp и возвращает payload ответа или None
    (уведомление, ответ или некорректное сообщение — как upstream, без ответа).
    """

    def __init__(self, name: str = "vasya-s905", version: str = "0.1") -> None:
        self.name = name
        self.version = version
        self._handlers: dict[str, ToolHandler] = {}

    def register(self, tool_name: str, handler: ToolHandler) -> None:
        if tool_name not in DEVICE_TOOLS:
            raise ValueError(f"инструмент {tool_name} не в белом списке")
        self._handlers[tool_name] = handler

    def tools(self) -> list[dict[str, Any]]:
        return [DEVICE_TOOLS[n].to_dict() for n in DEVICE_TOOLS if n in self._handlers]

    def handle(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        try:
            msg = parse_rpc(payload)
        except ProtocolError as exc:
            log.warning("MCP: отброшено некорректное сообщение: %s", exc)
            return None
        if not isinstance(msg, RpcRequest):
            return None
        if msg.method == "initialize":
            # params.capabilities.vision.url игнорируем: URL от сервера не принимаем
            return result(msg.id, {"protocolVersion": MCP_PROTOCOL_VERSION,
                                   "capabilities": {"tools": {}},
                                   "serverInfo": {"name": self.name, "version": self.version}})
        if msg.method == "tools/list":
            return result(msg.id, {"tools": self.tools(), "nextCursor": ""})
        if msg.method == "tools/call":
            return self._call(msg)
        return error(msg.id, METHOD_NOT_FOUND, f"Method not implemented: {msg.method[:64]}")

    def _call(self, msg: RpcRequest) -> dict[str, Any]:
        name = msg.params.get("name")
        if not isinstance(name, str):
            return error(msg.id, INVALID_PARAMS, "Missing tool name")
        try:
            args = validate_tool_call(name, msg.params.get("arguments"))
            handler = self._handlers.get(name)
            if handler is None:
                raise McpError(INVALID_PARAMS, f"Unknown tool: {name[:64]}")
        except McpError as exc:
            return error(msg.id, exc.code, exc.message)
        try:
            value = handler(args)
        except Exception:  # noqa: BLE001 — инструмент не должен ронять соединение
            log.exception("MCP: ошибка инструмента %s", name)
            return error(msg.id, INTERNAL_ERROR, f"Tool failed: {name}")
        return result(msg.id, tool_text_result(_to_text(value)))


def _to_text(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
