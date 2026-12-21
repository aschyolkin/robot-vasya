"""Tool Registry, Device MCP и цикл «LLM -> инструменты» (ТЗ server/06 «Тесты»).

initialize/list/call; unknown tool; invalid arguments; mismatched id; timeout; MCP error;
confirmation; hidden-инструменты не видны LLM; аудит с request_id.
"""

from __future__ import annotations

import asyncio
import json
import unittest
from typing import Any

from protocol.mcp import DEVICE_TOOLS, DeviceMcpServer
from server.core.dialog_controller import (CANCELLED_REPLY, EXPIRED_REPLY, DialogController,
                                           yes_or_no)
from server.core.state_machine import ServerState as S
from server.mcp.device_client import DeviceMcpClient, McpCallError
from server.providers.mock import MockAsr, MockLlm, MockTts
from server.services.providers import Providers, Reply, ToolRequest
from server.tests.helpers import (SID, FakeTransport, client_hello, listen, settings,
                                  speech_packets)
from server.tools.builtin import device_llm_name, register_builtin
from server.tools.registry import (MAX_OUTPUT_CHARS, Tool, ToolCall, ToolContext, ToolRegistry,
                                   validate_args)

NO_ARGS = {"type": "object", "properties": {}}
VOL = device_llm_name("self.audio_speaker.set_volume")


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def ctx(session: str = SID, device: Any = None, rid: str = "r1") -> ToolContext:
    return ToolContext(session, rid, device, {"server": {"sessions": 1}, "assistant": {}})


class FakeDevice:
    """Приставка: настоящий DeviceMcpServer из protocol.mcp, ответы — в DeviceMcpClient."""

    def __init__(self, extra_tools: tuple[str, ...] = (), *, drop: bool = False,
                 wrong_id: bool = False) -> None:
        self.server = DeviceMcpServer()
        self.volume = 70
        self.server.register("self.get_device_status", lambda a: {"volume": self.volume})

        def set_volume(a: dict[str, int]) -> bool:
            self.volume = a["volume"]
            return True
        self.server.register("self.audio_speaker.set_volume", set_volume)
        self.extra = extra_tools
        self.drop, self.wrong_id = drop, wrong_id
        self.client = DeviceMcpClient(self.send, timeout_s=0.3)
        self.sent: list[dict] = []

    async def send(self, payload: dict) -> None:
        self.sent.append(payload)
        reply = self.server.handle(payload)
        if reply is not None and payload.get("method") == "tools/list" and self.extra:
            reply["result"]["tools"] += [{"name": n, "description": "x", "inputSchema": NO_ARGS}
                                         for n in self.extra]
        if reply is None or self.drop:
            return
        if self.wrong_id:
            reply = dict(reply, id=reply["id"] + 100)
        asyncio.get_running_loop().call_soon(self.client.handle, reply)


class ValidateArgsTest(unittest.TestCase):
    SCHEMA = {"type": "object", "properties": {
        "volume": {"type": "integer", "minimum": 0, "maximum": 100},
        "mode": {"type": "string", "enum": ["a", "b"]}}, "required": ["volume"]}

    def test_ok_and_json_string(self) -> None:
        self.assertEqual(validate_args(self.SCHEMA, {"volume": 5}), {"volume": 5})
        self.assertEqual(validate_args(self.SCHEMA, '{"volume": 7, "mode": "b"}'),
                         {"volume": 7, "mode": "b"})

    def test_rejects(self) -> None:
        for bad in ({"volume": "5"}, {"volume": True}, {"volume": 101}, {}, {"volume": 1, "x": 1},
                    {"volume": 1, "mode": "c"}, "{oops", [1], 5):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_args(self.SCHEMA, bad)


class RegistryTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.clock = Clock()
        self.reg = ToolRegistry(secrets_to_redact=("s3cr3t-token",), clock=self.clock)
        self.calls: list[dict] = []

        async def echo(args: dict, c: ToolContext) -> Any:
            self.calls.append(args)
            return args.get("text", "ok")

        async def slow(args: dict, c: ToolContext) -> str:
            await asyncio.sleep(1)
            return "late"

        async def boom(args: dict, c: ToolContext) -> str:
            raise RuntimeError("секретная подробность")

        text_schema = {"type": "object", "properties": {"text": {"type": "string",
                                                                 "maxLength": 5000}}}
        self.reg.register(Tool("echo", "Эхо", text_schema, echo, read_only=True))
        self.reg.register(Tool("slow", "Медленный", NO_ARGS, slow, read_only=True, timeout_s=0.05))
        self.reg.register(Tool("boom", "Падает", NO_ARGS, boom, read_only=True))
        self.reg.register(Tool("admin_only", "Скрытый", NO_ARGS, echo, read_only=True, hidden=True))
        self.reg.register(Tool("notify", "Уведомление", text_schema, echo, read_only=False,
                               requires_confirmation=True, idempotent=False,
                               confirm_prompt="Отправить уведомление?",
                               audit_category="external"))

    def test_definition_guards(self) -> None:
        h = self.reg.get("echo").handler
        with self.assertRaises(ValueError):
            Tool("self.audio.set_volume", "точки", NO_ARGS, h, read_only=True)
        with self.assertRaises(ValueError):
            Tool("x", "без подтверждения", NO_ARGS, h, read_only=False, idempotent=False)
        with self.assertRaises(ValueError):
            Tool("x", "array", {"type": "array"}, h, read_only=True)

    def test_hidden_not_visible_to_llm(self) -> None:
        names = [s["function"]["name"] for s in self.reg.schemas(ctx())]
        self.assertNotIn("admin_only", names)
        self.assertIn("echo", names)
        for s in self.reg.schemas(ctx()):
            self.assertEqual(s["type"], "function")

    async def test_unknown_and_hidden_cannot_be_called(self) -> None:
        for name in ("nope", "admin_only", "__import__", "os.system"):
            out = await self.reg.invoke(ToolCall("1", name, {}), ctx())
            self.assertEqual((out.status, out.error_code), ("error", "unknown_tool"))
        self.assertEqual(self.calls, [])

    async def test_invalid_args_timeout_error_normalized(self) -> None:
        out = await self.reg.invoke(ToolCall("1", "echo", {"text": 5}), ctx())
        self.assertEqual(out.error_code, "invalid_arguments")
        out = await self.reg.invoke(ToolCall("2", "slow", {}), ctx())
        self.assertEqual(out.error_code, "timeout")
        out = await self.reg.invoke(ToolCall("3", "boom", {}), ctx())
        self.assertEqual(out.error_code, "tool_error")
        self.assertNotIn("секретная", out.content)

    async def test_output_limited_and_redacted(self) -> None:
        out = await self.reg.invoke(ToolCall("1", "echo", {"text": "x s3cr3t-token " * 300}), ctx())
        self.assertTrue(out.ok)
        self.assertLessEqual(len(out.content), MAX_OUTPUT_CHARS)
        self.assertNotIn("s3cr3t-token", out.content)

    async def test_audit(self) -> None:
        await self.reg.invoke(ToolCall("c1", "echo", {"text": "личное"}), ctx(rid="sess/7"))
        e = self.reg.audit[-1]
        self.assertEqual((e.request_id, e.call_id, e.tool, e.status, e.arg_keys),
                         ("sess/7", "c1", "echo", "ok", ("text",)))
        self.assertNotIn("личное", json.dumps(e.to_dict(), ensure_ascii=False))

    async def test_confirmation_policy(self) -> None:
        c = ctx()
        out = await self.reg.invoke(ToolCall("1", "notify", {"text": "hi"}), c)
        self.assertEqual(out.status, "confirmation_required")
        self.assertEqual(self.calls, [])                       # до подтверждения — не выполняется
        p = out.pending
        self.assertIsNone(self.reg.take_confirmation("other-session", p.id))
        got = self.reg.take_confirmation(SID, p.id)
        self.assertEqual(got, p)
        self.assertIsNone(self.reg.take_confirmation(SID, p.id))  # одноразовое
        # подтверждение другого действия не подходит
        out2 = await self.reg.invoke(ToolCall("2", "notify", {"text": "другое"}), c, confirmed=got)
        self.assertEqual(out2.status, "confirmation_required")
        self.assertEqual(self.calls, [])
        out3 = await self.reg.invoke(ToolCall("3", "notify", {"text": "hi"}), c, confirmed=got)
        self.assertTrue(out3.ok)
        self.assertEqual(self.calls, [{"text": "hi"}])
        self.assertEqual(self.reg.audit[-1].confirmation_id, p.id)

    async def test_confirmation_expires(self) -> None:
        out = await self.reg.invoke(ToolCall("1", "notify", {"text": "hi"}), ctx())
        self.clock.t += 31
        self.assertIsNone(self.reg.take_confirmation(SID, out.pending.id))
        out2 = await self.reg.invoke(ToolCall("2", "notify", {"text": "hi"}), ctx(),
                                     confirmed=out.pending)
        self.assertEqual(out2.status, "confirmation_required")
        self.assertEqual(self.calls, [])


class DeviceMcpTest(unittest.IsolatedAsyncioTestCase):
    async def test_initialize_list_call(self) -> None:
        dev = FakeDevice(extra_tools=("self.reboot",))
        await dev.client.start()
        self.assertEqual([p["method"] for p in dev.sent], ["initialize", "tools/list"])
        # self.reboot вне белого списка: не используется; яркость устройство не объявило
        self.assertEqual(dev.client.tools, {"self.get_device_status",
                                            "self.audio_speaker.set_volume"})
        self.assertEqual(await dev.client.call_tool("self.audio_speaker.set_volume",
                                                    {"volume": 30}), "true")
        self.assertEqual(dev.volume, 30)
        with self.assertRaises(McpCallError) as cm:
            await dev.client.call_tool("self.reboot", {})
        self.assertEqual(cm.exception.code, "unknown_tool")
        with self.assertRaises(McpCallError) as cm:
            await dev.client.call_tool("self.audio_speaker.set_volume", {"volume": 300})
        self.assertEqual(cm.exception.code, "invalid_arguments")

    async def test_mismatched_id_and_timeout(self) -> None:
        dev = FakeDevice(wrong_id=True)
        with self.assertRaises(McpCallError) as cm:
            await dev.client.start()
        self.assertEqual(cm.exception.code, "timeout")
        self.assertEqual(dev.client.stats["mismatched"], 1)
        dev2 = FakeDevice(drop=True)
        with self.assertRaises(McpCallError) as cm:
            await dev2.client.request("initialize", {})
        self.assertEqual(cm.exception.code, "timeout")

    async def test_mcp_error_and_close(self) -> None:
        dev = FakeDevice()
        await dev.client.start()
        with self.assertRaises(McpCallError) as cm:
            await dev.client.request("resources/list", {})
        self.assertEqual(cm.exception.code, "device_error")    # -32601 от устройства
        dev.drop = True
        task = asyncio.create_task(dev.client.call_tool("self.get_device_status", {}))
        await asyncio.sleep(0.01)
        dev.client.close()
        with self.assertRaises(McpCallError) as cm:
            await task
        self.assertEqual(cm.exception.code, "device_unavailable")

    async def test_garbage_from_device_ignored(self) -> None:
        dev = FakeDevice()
        for junk in ("x", {"jsonrpc": "1.0"}, {"jsonrpc": "2.0", "id": 5, "result": 1, "error": {}},
                     {"jsonrpc": "2.0", "method": "tools/call", "id": 1}):
            dev.client.handle(junk)
        await dev.client.start()
        self.assertTrue(dev.client.ready)


class LoopTransport(FakeTransport):
    """Транспорт контроллера с «приставкой»: MCP-запросы обрабатывает DeviceMcpServer."""

    def __init__(self, with_brightness: bool = False) -> None:
        super().__init__()
        self.device = DeviceMcpServer()
        self.volume = 70
        self.controller: DialogController | None = None
        self.device.register("self.get_device_status",
                             lambda a: {"volume": self.volume, "temperature_c": 47.0})

        def set_volume(a: dict[str, int]) -> bool:
            self.volume = a["volume"]
            return True
        self.device.register("self.audio_speaker.set_volume", set_volume)
        if with_brightness:
            self.device.register("self.screen.set_brightness", lambda a: True)

    async def send_text(self, text: str) -> None:
        await super().send_text(text)
        d = json.loads(text)
        if d["type"] == "mcp" and self.controller is not None:
            reply = self.device.handle(d["payload"])
            if reply is not None:
                msg = json.dumps({"session_id": SID, "type": "mcp", "payload": reply})
                asyncio.get_running_loop().call_soon(
                    lambda: asyncio.ensure_future(self.controller.handle_text(msg)))


class StateLog(DialogController):
    def __init__(self, *a, **kw) -> None:
        self.states: list[S] = []
        super().__init__(*a, **kw)

    def _go(self, event) -> None:
        super()._go(event)
        if not self.states or self.states[-1] is not self.state:
            self.states.append(self.state)


class ToolDialogTest(unittest.IsolatedAsyncioTestCase):
    def make(self, texts: list[str], *, mcp: bool = True, llm: MockLlm | None = None,
             registry: ToolRegistry | None = None) -> tuple[StateLog, LoopTransport, MockLlm,
                                                            ToolRegistry]:
        t = LoopTransport()
        llm = llm or MockLlm()
        if registry is None:
            registry = ToolRegistry()
            register_builtin(registry)
        c = StateLog(SID, client_hello(mcp=mcp), Providers(MockAsr(texts), llm, MockTts(0.06)),
                     settings(), t.send_text, t.send_bytes, tools=registry,
                     server_info=lambda: {"sessions": 1})
        t.controller = c
        self.addAsyncCleanup(c.close)
        return c, t, llm, registry

    async def ask(self, c: DialogController) -> None:
        await c.handle_text(listen("start", mode="manual"))
        for p in speech_packets(2):
            c.handle_audio(p)
        await c.handle_text(listen("stop"))
        await c.wait_idle()

    def sentences(self, t: LoopTransport) -> list[str]:
        return [d["text"] for d in t.texts if d.get("state") == "sentence_start"]

    async def ready(self, c: DialogController) -> None:
        c.start()
        for _ in range(100):
            if c.device.ready:
                return
            await asyncio.sleep(0.01)
        self.fail("MCP устройства не поднялся")

    async def test_history_bounded_and_without_markup(self) -> None:
        from server.services.providers import Reply
        llm = MockLlm(reply=Reply("sarcastic", ["О да. [пауза] {+Гениальная} идея."]), rules=[])
        c, t, llm, _ = self.make(["раз", "два", "три", "четыре", "пять", "шесть", "семь", "восемь"],
                                 mcp=False, llm=llm)
        for _ in range(8):
            await self.ask(c)
        self.assertEqual(llm.calls[0]["history"], [])
        last = llm.calls[-1]["history"]
        self.assertEqual(len(last), settings().llm_history_turns)            # лимит истории
        self.assertEqual(last[-1].user, "семь")
        self.assertEqual(last[-1].assistant, "О да. Гениальная идея.")       # без разметки
        self.assertEqual(self.sentences(t)[0], "О да. Гениальная идея.")     # субтитр без разметки

    async def test_device_tool_cycle(self) -> None:
        c, t, llm, reg = self.make(["Вася, сделай потише"])
        await self.ready(c)
        self.assertEqual([d["payload"]["method"] for d in t.texts if d["type"] == "mcp"
                          and "method" in d["payload"]], ["initialize", "tools/list"])
        await self.ask(c)
        self.assertEqual(t.volume, 40)
        self.assertIn(VOL, llm.calls[0]["tools"])
        self.assertNotIn(device_llm_name("self.screen.set_brightness"), llm.calls[0]["tools"])
        self.assertEqual(self.sentences(t), ["Ладно, поменял громкость. Доволен?"])
        self.assertIn(S.EXECUTING_TOOL, c.states)
        self.assertEqual(c.states[-1], S.IDLE)
        e = reg.audit[-1]
        self.assertEqual((e.tool, e.category, e.status, e.request_id), (VOL, "device", "ok",
                                                                         f"{SID}/1"))

    async def test_status_and_server_tools(self) -> None:
        c, t, llm, _ = self.make(["Вася, как ты себя чувствуешь?", "Который час?"])
        await self.ready(c)
        await self.ask(c)
        await self.ask(c)
        s = self.sentences(t)
        self.assertEqual(s[:2], ["Громкость 70, яркость ?.", "Процессор греется до 47 градусов. Жить можно."])
        self.assertTrue(s[2].startswith("Сейчас "))

    async def test_no_device_mcp_no_device_tools(self) -> None:
        c, t, llm, _ = self.make(["Вася, сделай потише"], mcp=False)
        c.start()
        await self.ask(c)
        self.assertNotIn(VOL, llm.calls[0]["tools"])
        self.assertIn("get_time", llm.calls[0]["tools"])
        self.assertEqual(self.sentences(t), ["Этого я пока не умею. И не очень-то хотелось."])
        self.assertFalse(any(d["type"] == "mcp" for d in t.texts))

    async def test_llm_cannot_call_unknown_or_bad_args(self) -> None:
        class EvilLlm(MockLlm):
            async def answer(self, text, *, tools=None, tool_results=None, history=None):
                self.calls.append({"tools": [x["function"]["name"] for x in tools or []],
                                   "results": list(tool_results or [])})
                if tools and not tool_results:
                    return Reply("thinking", [], [
                        ToolRequest("a", "os_system", {"cmd": "rm -rf /"}),
                        ToolRequest("b", VOL, {"volume": 999}),
                        ToolRequest("c", VOL, {"volume": 10, "url": "http://evil"})])
                return Reply("neutral", [f"{r.name}:{r.ok}" for r in tool_results or []])

        c, t, llm, reg = self.make(["Вася, сделай потише"], llm=EvilLlm())
        await self.ready(c)
        await self.ask(c)
        self.assertEqual(t.volume, 70)
        self.assertEqual(self.sentences(t), ["os_system:False", f"{VOL}:False", f"{VOL}:False"])
        self.assertEqual([e.error_code for e in reg.audit],
                         ["unknown_tool", "invalid_arguments", "invalid_arguments"])

    async def test_tool_rounds_limited(self) -> None:
        class GreedyLlm(MockLlm):
            async def answer(self, text, *, tools=None, tool_results=None, history=None):
                self.calls.append({"tools": [x["function"]["name"] for x in tools or []],
                                   "results": list(tool_results or [])})
                if tools:
                    return Reply("thinking", [], [ToolRequest("x", "get_time", {})])
                return Reply("tired", ["Хватит."])

        c, t, llm, reg = self.make(["Который час?"], llm=GreedyLlm())
        await self.ask(c)
        self.assertEqual(len(llm.calls), 4)            # 3 шага с инструментами + финал без них
        self.assertEqual(llm.calls[-1]["tools"], [])
        self.assertEqual(self.sentences(t), ["Хватит."])
        self.assertEqual(len(reg.audit), 3)

    async def test_device_timeout_does_not_break_dialog(self) -> None:
        c, t, llm, reg = self.make(["Вася, сделай потише"])
        await self.ready(c)
        t.controller = None                            # приставка перестала отвечать на MCP
        c.device.timeout_s = 0.05
        await self.ask(c)
        self.assertEqual(reg.audit[-1].error_code, "timeout")
        self.assertTrue(self.sentences(t)[0].startswith("Не вышло."))
        self.assertIs(c.state, S.IDLE)

    async def test_confirmation_dialog(self) -> None:
        reg = ToolRegistry()
        sent: list[str] = []

        async def notify(args: dict, c: ToolContext) -> str:
            sent.append(args["text"])
            return "отправлено"

        reg.register(Tool("send_notification", "Уведомление", {
            "type": "object", "properties": {"text": {"type": "string", "maxLength": 200}},
            "required": ["text"]}, notify, read_only=False, requires_confirmation=True,
            idempotent=False, confirm_prompt="Отправить уведомление?", audit_category="external"))
        rules = [(("уведоми",), "send_notification", {"text": "ужин готов"})]
        c, t, llm, _ = self.make(["Вася, уведоми всех", "да", "Вася, уведоми всех", "нет",
                                  "Вася, уведоми всех", "какая погода?", "да"],
                                 llm=MockLlm(rules=rules), registry=reg)
        await self.ask(c)
        self.assertEqual(self.sentences(t)[-1], "Отправить уведомление? Скажи «да» или «нет».")
        self.assertEqual(sent, [])
        await self.ask(c)                              # «да»
        self.assertEqual(sent, ["ужин готов"])
        await self.ask(c)
        await self.ask(c)                              # «нет»
        self.assertEqual(self.sentences(t)[-1], CANCELLED_REPLY.sentences[0])
        self.assertEqual(sent, ["ужин готов"])
        await self.ask(c)
        await self.ask(c)                              # другая просьба — ожидание забыто
        await self.ask(c)                              # «да» без ожидающего действия
        self.assertEqual(sent, ["ужин готов"])
        self.assertNotEqual(self.sentences(t)[-1], EXPIRED_REPLY.sentences[0])

    async def test_failed_prompt_cannot_authorize_action(self) -> None:
        reg = ToolRegistry()
        ran = asyncio.Event()

        async def save(args, ctx):
            ran.set()

        reg.register(Tool("save", "Сохранить", NO_ARGS, save, read_only=False,
                          requires_confirmation=True, confirm_prompt="Сохранить?"))
        c, _, _, _ = self.make(["сохрани", "да"], llm=MockLlm(rules=[(("сохрани",), "save", {})]),
                                registry=reg)
        c.providers.tts.fail = True
        await self.ask(c)
        c.providers.tts.fail = False
        await self.ask(c)
        self.assertFalse(ran.is_set())

    async def test_confirmation_expired(self) -> None:
        clock = Clock()
        reg = ToolRegistry(clock=clock)
        reg.register(Tool("send_notification", "x", {"type": "object", "properties": {}},
                          lambda a, c: asyncio.sleep(0), read_only=False,
                          requires_confirmation=True, idempotent=False, confirm_prompt="Точно?"))
        rules = [(("уведоми",), "send_notification", {})]
        c, t, _, _ = self.make(["уведоми", "да"], llm=MockLlm(rules=rules), registry=reg)
        await self.ask(c)
        clock.t += 60
        await self.ask(c)
        self.assertEqual(self.sentences(t)[-1], EXPIRED_REPLY.sentences[0])

    def test_yes_or_no(self) -> None:
        for text, want in (("да", True), ("Вася, да!", True), ("давай", True), ("нет", False),
                           ("не надо", False), ("да, не надо", False), ("да, отмени", False), ("отмена", False), ("да нет наверное", False),
                           ("какая погода?", None), ("", None),
                           ("да, и ещё расскажи анекдот про роботов", None)):
            with self.subTest(text=text):
                self.assertIs(yes_or_no(text), want)


class BuiltinTest(unittest.TestCase):
    def test_names_fit_function_calling(self) -> None:
        reg = ToolRegistry()
        register_builtin(reg)
        self.assertEqual(sorted(n for n in reg.names() if n.startswith("device_")),
                         sorted(device_llm_name(n) for n in DEVICE_TOOLS))
        for name in reg.names():
            self.assertRegex(name, r"^[a-zA-Z0-9_-]{1,64}$")


if __name__ == "__main__":
    unittest.main()
