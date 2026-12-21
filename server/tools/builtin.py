"""Встроенные инструменты: серверные (только чтение) и прокси к MCP-инструментам приставки.

home_assistant_get_state и send_notification из примеров ТЗ появятся с интеграциями (n8n — этап
server/07): несуществующие инструменты не регистрируем.
"""

from __future__ import annotations

import datetime as dt
from typing import Any
from zoneinfo import ZoneInfo

from protocol.mcp import DEVICE_TOOLS

from ..mcp.device_client import McpCallError
from .registry import Tool, ToolContext, ToolFailure, ToolRegistry

_WEEKDAYS = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")
NO_ARGS: dict[str, Any] = {"type": "object", "properties": {}, "additionalProperties": False}


def device_llm_name(mcp_name: str) -> str:
    """self.audio_speaker.set_volume -> device_audio_speaker_set_volume (точки нельзя в function calling)."""
    return "device_" + mcp_name.removeprefix("self.").replace(".", "_")


def register_builtin(registry: ToolRegistry, *, timezone: str = "Europe/Moscow") -> None:
    tz = ZoneInfo(timezone)

    async def get_time(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
        now = dt.datetime.now(tz)
        return {"date": now.strftime("%Y-%m-%d"), "time": now.strftime("%H:%M"),
                "weekday": _WEEKDAYS[now.weekday()], "timezone": timezone}

    async def get_server_status(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
        return dict(ctx.info.get("server", {}))

    async def get_assistant_status(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
        return dict(ctx.info.get("assistant", {}))

    registry.register(Tool(
        "get_time", "Текущие дата, время и день недели.", NO_ARGS, get_time,
        read_only=True, timeout_s=1.0, audit_category="info"))
    registry.register(Tool(
        "get_server_status", "Состояние сервера ассистента: аптайм, число подключённых устройств, "
        "готовность распознавания/LLM/синтеза.", NO_ARGS, get_server_status,
        read_only=True, timeout_s=2.0, audit_category="info"))
    registry.register(Tool(
        "get_assistant_status", "Состояние текущего диалога и какие действия с приставкой доступны.",
        NO_ARGS, get_assistant_status, read_only=True, timeout_s=1.0, audit_category="info"))

    # Инструменты приставки: видимы, только если устройство их объявило в tools/list.
    for spec in DEVICE_TOOLS.values():
        mcp_name = spec.name
        schema = spec.to_dict()["inputSchema"]
        schema = dict(schema, additionalProperties=False)

        async def call(args: dict[str, Any], ctx: ToolContext, _name: str = mcp_name) -> str:
            if ctx.device is None or not ctx.device.ready:
                raise ToolFailure("device_unavailable", "Приставка недоступна")
            try:
                return await ctx.device.call_tool(_name, args)
            except McpCallError as exc:
                raise ToolFailure(exc.code, exc.message) from None

        registry.register(Tool(
            device_llm_name(mcp_name), spec.description, schema, call,
            read_only=not spec.args,          # get_device_status — чтение, set_* — изменение
            # громкость/яркость: обратимы, повтор с тем же значением безопасен — без подтверждения
            # (как upstream). Подтверждение — для необратимых/внешних действий (send_notification…).
            requires_confirmation=False, idempotent=True, timeout_s=6.0,
            audit_category="device",
            available=lambda ctx, _name=mcp_name: (ctx.device is not None and ctx.device.ready
                                                   and _name in ctx.device.tools)))
