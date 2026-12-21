"""Вызовы LLM и инструментов выполняются в задаче текущей реплики."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any

from protocol import Custom

from ..services.providers import Reply, ToolResultForLlm
from ..services.secrets_filter import find_secret
from ..storage import StoreError
from ..tools.registry import CONFIRM_TTL_S, ToolCall, ToolContext
from .state_machine import ServerEvent
from .vision_commands import (PendingVision, VisionCommand, confirms_vision, may_need_frame,
                              parse_vision_command, visual_topic)

log = logging.getLogger(__name__)
CANCELLED_REPLY = Reply("bored", ["Ну и ладно. Отменил."])
EXPIRED_REPLY = Reply("confused", ["Подтверждать уже нечего: время вышло. Попроси ещё раз."])
MAX_CALLS_PER_ROUND = 4
STORE_TIMEOUT_S = 3.0      # запись/чтение истории и памяти не должны тормозить диалог
_YES = frozenset({"да", "подтверждаю", "давай", "конечно", "ага", "угу", "выполняй", "согласен"})
_NO = frozenset({"нет", "отмена", "отмени", "не", "стоп", "отбой"})
_WORD_RE = re.compile(r"[а-яёa-z]+")
_NUMBER = r"(?:\d+|ноль|один|два|три|четыре|пять|шесть|семь|восемь|девять|десять|двадцать|сто)"
_CHAT = re.compile(
    r"(?:вася[,!]? )?(?:привет|как дела|расскажи (?:мне )?(?:сказку|анекдот|шутку)|"
    rf"посчитай до {_NUMBER}|сколько будет {_NUMBER} (?:плюс|минус|умножить на|разделить на) {_NUMBER}|"
    r"расскажи (?:мне )?(?:сказку |историю )?про "
    r"(?:космос|солнечную систему|планеты|динозавров|животных|зв[её]зды|ч[её]рные дыры)"
    r"(?: в (?:\d+|двух|тр[её]х|четыр[её]х|пяти) предложениях)?)"
    r"[.!?]*"
)


def chat_only(text: str) -> bool:
    """Пропускаем выбор действия только для самостоятельных разговорных реплик."""
    phrase = " ".join(text.lower().split())
    return _CHAT.fullmatch(phrase) is not None


def yes_or_no(text: str) -> bool | None:
    """Ответ пользователя на подтверждение: True — да, False — нет, None — это новая просьба.
    Решает код по словам пользователя, а не LLM (ТЗ server/06 «Confirmation policy»)."""
    words = [w for w in _WORD_RE.findall(text.lower()) if w not in ("вася", "васька")]
    if not words or len(words) > 4:
        return None
    if _NO.intersection(words):
        return False
    if words[0] in _YES:
        return True
    return None


def _args_json(arguments: object) -> str:
    try:
        return json.dumps(arguments, ensure_ascii=False)
    except (TypeError, ValueError):
        return "{}"


class ToolLoopMixin:
    def _tool_ctx(self, request_id: int) -> ToolContext:
        device_tools = []
        if self.tools is not None and self.device is not None:
            probe = ToolContext(self.session_id, "", self.device)
            device_tools = [t.name for t in self.tools.visible(probe) if t.audit_category == "device"]
        info = {"server": self._server_info(),
                "assistant": {"state": self.state.value, "listen_mode": self.mode.value,
                              "device_mcp": bool(self.device and self.device.ready),
                              "device_tools": device_tools}}
        return ToolContext(self.session_id, f"{self.session_id}/{request_id}", self.device, info,
                           self.device_id)

    async def _memories(self) -> dict[str, Any]:
        """kwargs для LLM: записи памяти устройства (только при включённой памяти)."""
        if not self.settings.memory_enabled or self.store is None or not self.device_id:
            return {}
        try:
            self.timing.mark("memory_start")
            items = await asyncio.wait_for(self.store.list_memories(
                self.device_id, self.settings.memory_prompt_items), STORE_TIMEOUT_S)
        except (StoreError, asyncio.TimeoutError):
            log.warning("сессия %s: память недоступна", self.session_id)
            return {"memories": []}
        finally:
            self.timing.mark("memory_end")
        return {"memories": [f"#{m.id} [{m.created_at:%Y-%m-%d}, {m.category}] {m.content}"
                             for m in items]}

    async def _answer(self, text: str, schemas: list, results: list, mem: dict):
        llm = self.providers.llm
        trace = self.timing
        trace.mark("llm_start")
        kwargs = dict(tool_results=results, history=self._turns(), **mem)
        if self.settings.llm_stream and (not schemas or (not results and chat_only(text))):
            stream = getattr(llm, "stream_with_fallback", None)
            if stream is not None:
                return stream(text, on_token=lambda: trace.first("first_token"),
                              first_timeout=min(5.0, self.settings.provider_timeout_s / 2), **kwargs)
        reply = await self._call(llm.answer(text, tools=schemas, **kwargs))
        trace.mark("llm_end")
        return reply

    async def _vision_reply(self, text: str) -> Reply | None:
        vision = getattr(self, "vision", None)
        target = self._visual_topic if self._clock() < self._visual_until else ""
        self._visual_topic = ""
        detailed = getattr(vision, "describe", True) is not None
        command = parse_vision_command(text, vision_enabled=vision is not None,
                                       target=target, detailed=detailed)
        confirmation = None
        if isinstance(self._pending, PendingVision):
            pending, self._pending = self._pending, None
            if command is None and (confirms_vision(text) or yes_or_no(text) is not None):
                confirmation = pending
                command = pending.command
        if (command is None and vision is not None and self._pending is None
                and not chat_only(text) and yes_or_no(text) is None
                and may_need_frame(text) and not find_secret(text)):
            classify = getattr(self.providers.llm, "visual_intent", None)
            if classify is not None:
                try:
                    async with asyncio.timeout(3):
                        intent = await classify(text)
                except Exception as exc:
                    log.warning("Выбор режима зрения недоступен (%s)", type(exc).__name__)
                    self.stats["vision_router_error"] = self.stats.get("vision_router_error", 0) + 1
                    intent = "chat"
                # Классификатор выбирает только чтение. Сам вопрос берём из ASR.
                if intent in ("describe", "check", "gesture", "identify"):
                    if intent == "gesture" and detailed and re.search(r"жест|пальц", text, re.I):
                        intent = "describe"
                    command = VisionCommand(intent, text if intent == "describe" else "")
                    self.stats["vision_inferred"] = self.stats.get("vision_inferred", 0) + 1
        if command is None:
            return None
        if self._pending is not None:
            self._forget_confirmation()
        # Не включаем имена, описание кадра и ответы зрения в историю и контекст LLM.
        if self._delivery is not None:
            self._delivery.user = ""
        if confirmation is not None:
            if not confirms_vision(text):
                return CANCELLED_REPLY
            if self._clock() >= confirmation.expires_at:
                return EXPIRED_REPLY
        if command.action == "preview":
            if not self._camera_preview:
                return Reply("confused", ["На этом экране просмотр камеры недоступен."])
            visible = command.argument == "show"
            await self._send(Custom(self.session_id, {
                "namespace": "jarvis", "event": "camera_preview", "visible": visible}))
            return Reply("neutral", ["Показываю." if visible else "Убрал."])
        if vision is None:
            return Reply("confused", ["Зрение сейчас недоступно."])
        action, argument = command.action, command.argument
        if find_secret(argument):
            return Reply("confused", ["Повтори запрос без секретных данных."])
        if action in {"enroll", "forget"} and self._speaker and self._vad is None:
            return Reply("confused", ["Для изменения записи лица нужен голосовой режим."])
        if action in {"enroll", "forget"} and confirmation is None:
            if not argument:
                return Reply("curious", ["Повтори команду и назови имя."])
            self._pending = PendingVision(command, self._clock() + CONFIRM_TTL_S)
            prompt = (f"Запомнить твоё лицо под именем {argument}?" if action == "enroll"
                      else f"Забыть лицо с именем {argument}?")
            return Reply("curious", [f"{prompt} Скажи «Вася, подтверждаю» или «нет»."])
        options = {}
        if action in ("describe", "gesture", "objects") and self._scene_at is not None:
            options["lookback_ms"] = min(1800, max(0, round((self._clock() - self._scene_at) * 1000)))
        answer = await self._call(vision.ask(action, argument, **options))
        if action == "describe" and vision.described:
            self._visual_topic = visual_topic(argument)
            self._visual_until = self._clock() + 45
        return Reply("neutral", [answer])

    async def _think(self, text: str, request_id: int) -> Reply | AsyncIterator[Reply]:
        """LLM с инструментами: до max_tool_rounds шагов «LLM просит вызов -> реестр -> LLM»."""
        self._tools_used = []
        direct = await self._vision_reply(text)
        if direct is not None:
            return direct
        ctx = self._tool_ctx(request_id)
        if self.settings.history_enabled and self.settings.history_restore_messages:
            _, mem = await asyncio.gather(self.restore(), self._memories())
        else:
            mem = await self._memories()
        pending, self._pending = self._pending, None
        if pending is not None and self.tools is not None:
            answer = yes_or_no(text)
            confirmed = self.tools.take_confirmation(self.session_id, pending.id)
            if answer is False:
                log.info("сессия %s/%d: действие %s отменено пользователем", self.session_id,
                         request_id, pending.tool)
                return CANCELLED_REPLY
            if answer is True:
                if confirmed is None:
                    return EXPIRED_REPLY
                self._go(ServerEvent.TOOL_CALL)
                outcome = await self.tools.invoke(
                    ToolCall(f"confirm-{confirmed.id}", confirmed.tool, confirmed.arguments), ctx,
                    confirmed=confirmed)
                self._tools_used.append(outcome.name)
                self._go(ServerEvent.TOOL_DONE)
                if outcome.name.startswith("memory_"):
                    mem = await self._memories()       # LLM должна видеть память уже после изменения
                result = ToolResultForLlm(outcome.call_id, outcome.name, outcome.ok, outcome.content,
                                          _args_json(confirmed.arguments))
                return await self._answer(self._pending_text, [], [result], mem)
            # не «да» и не «нет» — новая просьба, ожидавшее действие забыто
        schemas = self.tools.schemas(ctx) if self.tools is not None and self.settings.llm_tools else []
        results: list[ToolResultForLlm] = []
        for _ in range(self.settings.max_tool_rounds):
            reply = await self._answer(text, schemas, results, mem)
            if not isinstance(reply, Reply):
                return reply
            if not reply.tool_calls or not schemas:
                return replace(reply, tool_calls=[])
            self._go(ServerEvent.TOOL_CALL)
            for req in reply.tool_calls[:MAX_CALLS_PER_ROUND]:
                outcome = await self.tools.invoke(ToolCall(req.id, req.name, req.arguments), ctx)
                self._tools_used.append(outcome.name)
                if outcome.status == "confirmation_required" and outcome.pending is not None:
                    self._go(ServerEvent.TOOL_DONE)
                    self._pending, self._pending_text = outcome.pending, text
                    return Reply("curious", [f"{outcome.pending.prompt} Скажи «да» или «нет»."])
                results.append(ToolResultForLlm(outcome.call_id, outcome.name, outcome.ok,
                                                outcome.content, _args_json(req.arguments)))
            self._go(ServerEvent.TOOL_DONE)
        # шаги кончились — просим ответ без инструментов
        return await self._answer(text, [], results, mem)
