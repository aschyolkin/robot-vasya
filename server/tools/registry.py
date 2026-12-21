"""Tool Registry (ТЗ server/06): единый белый список инструментов для LLM.

* Инструмент — заранее написанный Python-обработчик + JSON Schema аргументов + политика
  (read_only, requires_confirmation, idempotent, timeout, audit category, hidden).
* LLM видит только схемы видимых инструментов; имена для LLM — `^[a-zA-Z0-9_-]{1,64}$`
  (требование function calling DeepSeek/OpenAI: точек в имени быть не может).
* Вызов по имени — только из реестра: никаких eval/exec/импорта по строке/shell/URL от LLM.
* Аргументы проверяются по схеме до обработчика; результат обрезается и очищается от секретов;
  ошибки нормализуются в короткие коды; каждый вызов — запись аудита с request_id.
* Действие с побочным эффектом и requires_confirmation — только после подтверждения
  пользователя, привязанного к хешу действия и ограниченного по времени. Ответ LLM
  подтверждением не является: подтверждение выдаёт DialogController по ответу пользователя.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import secrets
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

log = logging.getLogger(__name__)
audit_log = logging.getLogger("vasya.audit")

LLM_NAME_RE = re.compile(r"[a-zA-Z0-9_-]{1,64}")
MAX_OUTPUT_CHARS = 1000
MAX_DESCRIPTION_CHARS = 300
CONFIRM_TTL_S = 30.0
AUDIT_KEEP = 200


class ToolArgError(ValueError):
    """Аргументы не соответствуют схеме. Текст — без значений аргументов."""


class ToolFailure(Exception):
    """Обработчик сообщает понятную ошибку (код + короткий текст для LLM)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


@dataclass
class ToolContext:
    session_id: str
    request_id: str
    device: Any = None          # server.mcp.DeviceMcpClient или None
    info: dict[str, Any] = field(default_factory=dict)   # состояние сессии/сервера для инструментов
    device_id: str = ""         # устройство сессии (изоляция памяти/истории между устройствами)


Handler = Callable[[dict[str, Any], ToolContext], Awaitable[Any]]
# До подтверждения: проверить действие и вернуть текст вопроса пользователю (ToolFailure — отказ).
Prepare = Callable[[dict[str, Any], ToolContext], Awaitable[str]]


@dataclass(frozen=True)
class Tool:
    name: str                    # имя для LLM
    description: str
    parameters: dict[str, Any]   # JSON Schema (подмножество, см. validate_args)
    handler: Handler
    read_only: bool
    requires_confirmation: bool = False
    idempotent: bool = True
    timeout_s: float = 5.0
    audit_category: str = "general"
    hidden: bool = False         # только для пользователя/админки, LLM не видит
    confirm_prompt: str = ""     # что спросить у пользователя
    prepare: Prepare | None = None   # динамический вопрос (с подробностями действия) вместо confirm_prompt
    available: Callable[[ToolContext], bool] = lambda ctx: True

    def __post_init__(self) -> None:
        if not LLM_NAME_RE.fullmatch(self.name):
            raise ValueError(f"имя инструмента {self.name!r} не подходит для function calling")
        if self.parameters.get("type") != "object":
            raise ValueError(f"{self.name}: схема аргументов должна быть object")
        if not self.read_only and not self.requires_confirmation and not self.idempotent:
            raise ValueError(f"{self.name}: неидемпотентное действие без подтверждения")
        if self.requires_confirmation and not (self.confirm_prompt or self.prepare):
            raise ValueError(f"{self.name}: нужен confirm_prompt")

    def schema(self) -> dict[str, Any]:
        """Описание для function calling (формат OpenAI/DeepSeek tools)."""
        return {"type": "function",
                "function": {"name": self.name,
                             "description": self.description[:MAX_DESCRIPTION_CHARS],
                             "parameters": self.parameters}}


@dataclass(frozen=True)
class ToolCall:
    """Запрос LLM на вызов. id — от LLM (для сопоставления результата), не доверяем."""
    id: str
    name: str
    arguments: Any


@dataclass(frozen=True)
class PendingConfirmation:
    id: str
    session_id: str
    tool: str
    arguments: dict[str, Any]
    action_hash: str
    request_id: str
    expires_at: float
    prompt: str


@dataclass(frozen=True)
class ToolOutcome:
    call_id: str
    name: str
    status: str                  # ok | error | confirmation_required
    content: str                 # для LLM: результат или нормализованная ошибка
    error_code: str | None = None
    pending: PendingConfirmation | None = None

    @property
    def ok(self) -> bool:
        return self.status == "ok"


@dataclass(frozen=True)
class AuditEntry:
    ts: float
    session_id: str
    request_id: str
    call_id: str
    tool: str
    category: str
    read_only: bool
    status: str
    error_code: str | None
    duration_ms: int
    arg_keys: tuple[str, ...]    # без значений: в аргументах может быть речь пользователя
    confirmation_id: str | None

    def to_dict(self) -> dict[str, Any]:
        return {k: (list(v) if isinstance(v, tuple) else v) for k, v in self.__dict__.items()}


FinishAction = Callable[[AuditEntry], Awaitable[None]]


# --- проверка аргументов -------------------------------------------------------------------------

_TYPES: dict[str, Callable[[Any], bool]] = {
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "string": lambda v: isinstance(v, str),
    "boolean": lambda v: isinstance(v, bool),
}


def validate_args(schema: dict[str, Any], args: Any) -> dict[str, Any]:
    """Подмножество JSON Schema: object с properties (integer/number/string/boolean, enum,
    minimum/maximum, maxLength), required; лишние ключи запрещены."""
    if args is None:
        args = {}
    if isinstance(args, str):           # LLM часто отдаёт arguments строкой JSON
        try:
            args = json.loads(args) if args.strip() else {}
        except ValueError:
            raise ToolArgError("arguments: не JSON") from None
    if not isinstance(args, dict):
        raise ToolArgError("arguments должен быть объектом")
    props: dict[str, Any] = schema.get("properties", {})
    extra = sorted(set(args) - set(props))
    if extra:
        raise ToolArgError(f"лишний аргумент {extra[0][:32]!r}")
    for name in schema.get("required", []):
        if name not in args:
            raise ToolArgError(f"нет обязательного аргумента {name!r}")
    out: dict[str, Any] = {}
    for name, value in args.items():
        spec = props[name]
        check = _TYPES.get(spec.get("type", ""))
        if check is None or not check(value):
            raise ToolArgError(f"{name}: ожидается {spec.get('type')}")
        if "enum" in spec and value not in spec["enum"]:
            raise ToolArgError(f"{name}: значение не из списка")
        if "minimum" in spec and value < spec["minimum"]:
            raise ToolArgError(f"{name}: меньше {spec['minimum']}")
        if "maximum" in spec and value > spec["maximum"]:
            raise ToolArgError(f"{name}: больше {spec['maximum']}")
        if isinstance(value, str) and len(value) > spec.get("maxLength", 500):
            raise ToolArgError(f"{name}: слишком длинная строка")
        out[name] = value
    return out


def action_hash(session_id: str, tool: str, args: dict[str, Any]) -> str:
    canon = json.dumps([session_id, tool, args], sort_keys=True, ensure_ascii=False,
                       separators=(",", ":"))
    return hashlib.sha256(canon.encode()).hexdigest()


def _to_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


# --- реестр ---------------------------------------------------------------------------------------

class ToolRegistry:
    def __init__(self, *, secrets_to_redact: tuple[str, ...] = (),
                 clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time,
                 on_audit: Callable[[AuditEntry], None] | None = None) -> None:
        self._tools: dict[str, Tool] = {}
        self._secrets = tuple(s for s in secrets_to_redact if s and len(s) >= 4)
        self._clock, self._wall = clock, wall
        self._pending: dict[str, PendingConfirmation] = {}
        self.audit: deque[AuditEntry] = deque(maxlen=AUDIT_KEEP)
        self.on_audit = on_audit     # сохранение аудита в БД (server/09); сбой не ломает вызов
        self.begin_action: Callable[[AuditEntry], Awaitable[FinishAction]] | None = None

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"инструмент {tool.name} уже зарегистрирован")
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def visible(self, ctx: ToolContext) -> list[Tool]:
        """Инструменты, которые сейчас можно показать LLM: не hidden и доступны в этой сессии."""
        out = []
        for t in self._tools.values():
            if t.hidden:
                continue
            try:
                if t.available(ctx):
                    out.append(t)
            except Exception:  # noqa: BLE001 — сломанная проверка = инструмент недоступен
                log.exception("проверка доступности %s", t.name)
        return out

    def schemas(self, ctx: ToolContext) -> list[dict[str, Any]]:
        return [t.schema() for t in self.visible(ctx)]

    # --- подтверждения -----------------------------------------------------------------------

    def take_confirmation(self, session_id: str, confirmation_id: str) -> PendingConfirmation | None:
        """Одноразово забрать ожидающее подтверждение (своей сессии и не истёкшее)."""
        self._expire()
        p = self._pending.get(confirmation_id)
        if p is None or p.session_id != session_id:
            return None
        del self._pending[confirmation_id]
        return p

    def drop_confirmations(self, session_id: str) -> None:
        for cid in [c for c, p in self._pending.items() if p.session_id == session_id]:
            del self._pending[cid]

    def _expire(self) -> None:
        now = self._clock()
        for cid in [c for c, p in self._pending.items() if p.expires_at <= now]:
            del self._pending[cid]

    # --- вызов ---------------------------------------------------------------------------------

    async def invoke(self, call: ToolCall, ctx: ToolContext, *,
                     confirmed: PendingConfirmation | None = None) -> ToolOutcome:
        started = self._clock()
        call_id = str(call.id)[:64] or "-"
        name = call.name if isinstance(call.name, str) else ""
        tool = self._tools.get(name)
        args: dict[str, Any] = {}
        outcome: ToolOutcome
        finish = None
        try:
            if tool is None or name not in {t.name for t in self.visible(ctx)}:
                raise ToolFailure("unknown_tool", "Такого инструмента нет")
            args = validate_args(tool.parameters, call.arguments)
            if tool.requires_confirmation and not self._confirmed(tool, args, ctx, confirmed):
                prompt = tool.confirm_prompt
                if tool.prepare is not None:
                    prompt = self._clean(await asyncio.wait_for(tool.prepare(args, ctx), tool.timeout_s))
                outcome = self._ask_confirmation(tool, args, ctx, call_id, prompt)
            else:
                if not tool.read_only and self.begin_action is not None:
                    entry = self._entry(ctx, call_id, name, tool, "started", None, started,
                                        args, confirmed)
                    try:
                        finish = await self.begin_action(entry)
                    except Exception as exc:
                        log.warning("аудит действия недоступен (%s)", type(exc).__name__)
                        raise ToolFailure("audit_unavailable", "Не удалось записать действие") from None
                    if tool.requires_confirmation and not self._confirmed(tool, args, ctx, confirmed):
                        raise ToolFailure("confirmation_expired", "Подтверждение устарело")
                value = await asyncio.wait_for(tool.handler(args, ctx), tool.timeout_s)
                outcome = ToolOutcome(call_id, name, "ok", self._clean(_to_text(value)))
        except ToolArgError as exc:
            outcome = ToolOutcome(call_id, name, "error", f"Неверные аргументы: {exc}",
                                  "invalid_arguments")
        except ToolFailure as exc:
            outcome = ToolOutcome(call_id, name, "error", self._clean(exc.message), exc.code)
        except asyncio.TimeoutError:
            outcome = ToolOutcome(call_id, name, "error", "Инструмент не ответил вовремя",
                                  "timeout")
        except asyncio.CancelledError:
            await self._audit(self._entry(ctx, call_id, name, tool, "cancelled", None, started,
                                          args, confirmed), finish)
            raise
        except Exception as exc:  # noqa: BLE001 — сбой обработчика не роняет диалог
            log.error("инструмент %s: %s", name, exc.__class__.__name__)
            outcome = ToolOutcome(call_id, name, "error", "Инструмент завершился с ошибкой",
                                  "tool_error")
        await self._audit(self._entry(ctx, call_id, name, tool, outcome.status, outcome.error_code,
                                      started, args, confirmed or outcome.pending), finish)
        return outcome

    def _confirmed(self, tool: Tool, args: dict[str, Any], ctx: ToolContext,
                   confirmed: PendingConfirmation | None) -> bool:
        return (confirmed is not None and confirmed.session_id == ctx.session_id
                and confirmed.tool == tool.name
                and confirmed.action_hash == action_hash(ctx.session_id, tool.name, args)
                and confirmed.expires_at > self._clock())

    def _ask_confirmation(self, tool: Tool, args: dict[str, Any], ctx: ToolContext,
                          call_id: str, prompt: str) -> ToolOutcome:
        self._expire()
        self.drop_confirmations(ctx.session_id)    # одно ожидающее действие на сессию
        p = PendingConfirmation(secrets.token_hex(8), ctx.session_id, tool.name, args,
                                action_hash(ctx.session_id, tool.name, args), ctx.request_id,
                                self._clock() + CONFIRM_TTL_S, prompt)
        self._pending[p.id] = p
        return ToolOutcome(call_id, tool.name, "confirmation_required",
                           "Нужно подтверждение пользователя; действие не выполнено",
                           "confirmation_required", pending=p)

    def _clean(self, text: str) -> str:
        for s in self._secrets:
            text = text.replace(s, "***")
        if len(text) > MAX_OUTPUT_CHARS:
            text = text[:MAX_OUTPUT_CHARS - 1] + "…"
        return text

    def _entry(self, ctx: ToolContext, call_id: str, name: str, tool: Tool | None, status: str,
               error_code: str | None, started: float, args: dict[str, Any],
               confirmation: PendingConfirmation | None) -> AuditEntry:
        return AuditEntry(
            ts=self._wall(), session_id=ctx.session_id, request_id=ctx.request_id,
            call_id=call_id, tool=name[:64], category=tool.audit_category if tool else "unknown",
            read_only=tool.read_only if tool else True, status=status, error_code=error_code,
            duration_ms=int((self._clock() - started) * 1000), arg_keys=tuple(sorted(args)),
            confirmation_id=confirmation.id if confirmation else None)

    async def _audit(self, entry: AuditEntry, finish: FinishAction | None) -> None:
        self.audit.append(entry)
        try:
            if finish is not None:
                await finish(entry)
            elif self.on_audit is not None and entry.error_code != "audit_unavailable":
                self.on_audit(entry)
        except Exception:  # noqa: BLE001
            log.warning("аудит: не удалось передать запись в хранилище")
        audit_log.info("tool=%s category=%s session=%s request=%s call=%s status=%s%s %d мс",
                       entry.tool, entry.category, entry.session_id, entry.request_id,
                       entry.call_id, entry.status, f" error={entry.error_code}" if entry.error_code else "",
                       entry.duration_ms)
