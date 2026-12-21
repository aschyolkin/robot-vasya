"""Инструменты, выполняемые флоу n8n (ТЗ server/07, n8n/01).

Фиксированная таблица «имя инструмента -> путь webhook»: LLM выбирает только имя из реестра и
аргументы по схеме; URL, путь и параметры места (погода) задаёт сервер из настроек. Флоу Васи в n8n
отдельные (префикс «Vasya —», тег vasya), экспорт без credentials — n8n/exports/.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from ..core.config import Settings
from ..integrations.n8n import N8nClient, N8nError
from .registry import Tool, ToolContext, ToolFailure, ToolRegistry


@dataclass(frozen=True)
class N8nTool:
    name: str
    path: str                                # webhook path в n8n (фиксирован)
    description: str
    parameters: dict[str, Any]
    read_only: bool = True
    idempotent: bool = True
    requires_confirmation: bool = False
    confirm_prompt: str = ""
    timeout_s: float = 10.0
    # аргументы, которые добавляет сервер (не LLM); None — инструмент недоступен при этих настройках
    server_args: Callable[[Settings], dict[str, Any] | None] = field(default=lambda s: {})


def _weather_place(s: Settings) -> dict[str, Any] | None:
    if s.weather_latitude is None or s.weather_longitude is None:
        return None
    return {"latitude": s.weather_latitude, "longitude": s.weather_longitude,
            "place": s.weather_place, "timezone": s.timezone}


N8N_TOOLS: tuple[N8nTool, ...] = (
    N8nTool(
        "get_weather", "vasya-weather",
        "Погода в доме пользователя (место задано в настройках сервера): сейчас и прогноз на сегодня, "
        "завтра или неделю. Другие города не поддерживаются.",
        {"type": "object", "additionalProperties": False,
         "properties": {"day": {"type": "string", "enum": ["today", "tomorrow", "week"]}}},
        timeout_s=10.0, server_args=_weather_place),
)


def register_n8n_tools(registry: ToolRegistry, client: N8nClient, settings: Settings,
                       specs: tuple[N8nTool, ...] = N8N_TOOLS) -> list[str]:
    """Зарегистрировать доступные при этих настройках инструменты n8n. Возвращает их имена."""
    names = []
    for spec in specs:
        extra = spec.server_args(settings)
        if extra is None:
            continue

        async def handler(args: dict[str, Any], ctx: ToolContext, _spec: N8nTool = spec,
                          _extra: dict[str, Any] = extra) -> dict[str, Any]:
            request_id = str(uuid.uuid4())       # одна операция = один request_id (и на повторе)
            try:
                result = await client.execute(_spec.path, _spec.name, {**args, **_extra}, request_id,
                                              idempotent=_spec.idempotent)
            except N8nError as exc:
                raise ToolFailure(exc.code, exc.message) from None
            return result.data

        registry.register(Tool(
            spec.name, spec.description, spec.parameters, handler, read_only=spec.read_only,
            requires_confirmation=spec.requires_confirmation, idempotent=spec.idempotent,
            timeout_s=spec.timeout_s + 2.0, audit_category="n8n", confirm_prompt=spec.confirm_prompt))
        names.append(spec.name)
    return names
