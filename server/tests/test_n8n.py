"""server/07: клиент n8n и инструменты-флоу (без сети: httpx.MockTransport)."""

from __future__ import annotations

import asyncio
import json
import unittest

import httpx

from server.core.config import Settings
from server.integrations.n8n import N8nClient, N8nError
from server.tools.n8n_tools import N8N_TOOLS, N8nTool, register_n8n_tools
from server.tools.registry import ToolCall, ToolContext, ToolRegistry

TOKEN = "n8n-secret-token-123"
URL = "http://ix-n8n-n8n-1:30109"


class Fake:
    """n8n-заглушка: запоминает запросы, отвечает по сценарию."""

    def __init__(self, *answers) -> None:
        self.answers = list(answers)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        a = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(a, Exception):
            raise a
        if callable(a):
            return a(request)
        status, body = a
        return httpx.Response(status, content=body if isinstance(body, bytes) else json.dumps(body).encode())

    def body(self, i: int = -1) -> dict:
        return json.loads(self.requests[i].content)


def ok(data: dict):
    return lambda req: httpx.Response(200, json={"request_id": json.loads(req.content)["request_id"],
                                                 "ok": True, "data": data, "error": None})


def err(code: str, status: int = 400):
    return lambda req: httpx.Response(status, json={"request_id": json.loads(req.content)["request_id"],
                                                    "ok": False, "data": None,
                                                    "error": {"code": code, "message": "Ошибка флоу"}})


def client(fake: Fake) -> N8nClient:
    return N8nClient(URL, TOKEN, timeout_s=1, transport=httpx.MockTransport(fake), retry_delay_s=0)


class ClientTest(unittest.IsolatedAsyncioTestCase):
    async def test_contract_auth_and_fixed_url(self) -> None:
        fake = Fake(ok({"pong": True}))
        c = client(fake)
        self.addAsyncCleanup(c.close)
        r = await c.execute("vasya-ping", "ping", {}, "req-1", idempotent=True)
        self.assertEqual(r.data, {"pong": True})
        req = fake.requests[0]
        self.assertEqual(str(req.url), f"{URL}/webhook/vasya-ping")
        self.assertEqual(req.headers["authorization"], f"Bearer {TOKEN}")
        self.assertEqual(req.headers["idempotency-key"], "req-1")
        self.assertEqual(fake.body(), {"request_id": "req-1", "tool": "ping", "arguments": {}})

    async def test_path_from_table_only(self) -> None:
        c = client(Fake(ok({})))
        self.addAsyncCleanup(c.close)
        for path in ("../admin", "http://evil", "a/b", ""):
            with self.assertRaises(ValueError):
                await c.execute(path, "x", {}, "r", idempotent=True)

    async def test_errors_normalized(self) -> None:
        cases = [
            ((401, b"Authorization data is wrong!"), "auth_failed"),
            ((404, b'{"message":"not registered"}'), "workflow_not_found"),
            ((200, b"<html>"), "bad_response"),
            ((200, {"request_id": "other", "ok": True, "data": {}, "error": None}), "bad_response"),
            ((200, {"request_id": "r", "ok": True, "data": None, "error": None}), "bad_response"),
            (err("invalid_arguments"), "invalid_arguments"),
            (err("Stack Trace: at x"), "workflow_error"),           # код не по шаблону — общий
            (err("service_unavailable", 502), "service_unavailable"),  # ответ флоу, не повтор
        ]
        for answer, code in cases:
            fake = Fake(answer)
            c = client(fake)
            with self.assertRaises(N8nError) as cm:
                await c.execute("vasya-x", "x", {}, "r", idempotent=True)
            self.assertEqual(cm.exception.code, code, answer)
            await c.close()
        self.assertEqual(len(fake.requests), 1)

    async def test_retry_only_idempotent_same_request_id(self) -> None:
        fake = Fake(httpx.ConnectError("down"), ok({"v": 1}))
        c = client(fake)
        self.addAsyncCleanup(c.close)
        r = await c.execute("vasya-x", "x", {}, "dup-1", idempotent=True)
        self.assertEqual(r.data, {"v": 1})
        self.assertEqual([json.loads(q.content)["request_id"] for q in fake.requests], ["dup-1", "dup-1"])
        fake = Fake((503, b"busy"), ok({}))
        c2 = client(fake)
        self.addAsyncCleanup(c2.close)
        with self.assertRaises(N8nError) as cm:
            await c2.execute("vasya-x", "x", {}, "w-1", idempotent=False)    # побочное — без повтора
        self.assertEqual((cm.exception.code, len(fake.requests)), ("service_unavailable", 1))

    async def test_timeout(self) -> None:
        fake = Fake(httpx.ReadTimeout("slow"))
        c = client(fake)
        self.addAsyncCleanup(c.close)
        with self.assertRaises(N8nError) as cm:
            await c.execute("vasya-x", "x", {}, "t", idempotent=True)
        self.assertEqual((cm.exception.code, len(fake.requests)), ("timeout", 2))

    async def test_token_not_logged(self) -> None:
        fake = Fake(httpx.ConnectError("down"))
        c = client(fake)
        self.addAsyncCleanup(c.close)
        with self.assertLogs("server.integrations.n8n", "WARNING") as logs:
            with self.assertRaises(N8nError):
                await c.execute("vasya-x", "x", {"secret": "arg"}, "t", idempotent=True)
        self.assertNotIn(TOKEN, "\n".join(logs.output))
        self.assertNotIn("arg", "\n".join(logs.output))


class ToolsTest(unittest.IsolatedAsyncioTestCase):
    def setup(self, fake: Fake, **kw) -> ToolRegistry:
        s = Settings(**kw)
        reg = ToolRegistry()
        c = client(fake)
        self.addAsyncCleanup(c.close)
        self.names = register_n8n_tools(reg, c, s)
        return reg

    async def test_weather_needs_configured_place(self) -> None:
        reg = self.setup(Fake(ok({})))
        self.assertEqual(self.names, [])                      # место не задано — инструмента нет
        self.assertIsNone(reg.get("get_weather"))

    async def test_weather_server_args_override_llm(self) -> None:
        fake = Fake(ok({"place": "Дом", "day": {"t_max": 4}}))
        reg = self.setup(fake, weather_latitude=55.75, weather_longitude=37.62, weather_place="Дом")
        ctx = ToolContext("s", "s/1")
        out = await reg.invoke(ToolCall("c1", "get_weather", {"day": "tomorrow"}), ctx)
        self.assertTrue(out.ok, out.content)
        self.assertEqual(json.loads(out.content)["day"]["t_max"], 4)
        body = fake.body()
        self.assertEqual(body["tool"], "get_weather")
        self.assertEqual(body["arguments"], {"day": "tomorrow", "latitude": 55.75, "longitude": 37.62,
                                             "place": "Дом", "timezone": "Europe/Moscow"})
        # LLM не может подсунуть координаты/URL: лишние аргументы отклоняет реестр
        for args in ({"latitude": 0}, {"url": "http://evil"}, {"day": "yesterday"}):
            out = await reg.invoke(ToolCall("c2", "get_weather", args), ctx)
            self.assertEqual(out.error_code, "invalid_arguments")
        self.assertEqual(len(fake.requests), 1)
        self.assertEqual(reg.audit[-1].category, "n8n")

    async def test_workflow_failure_reaches_llm_normalized(self) -> None:
        reg = self.setup(Fake(err("service_unavailable", 502)), weather_latitude=1, weather_longitude=2)
        out = await reg.invoke(ToolCall("c1", "get_weather", {}), ToolContext("s", "s/1"))
        self.assertEqual((out.status, out.error_code), ("error", "service_unavailable"))

    async def test_side_effect_tool_needs_confirmation(self) -> None:
        """Шаблон для будущих флоу с побочным действием: без подтверждения n8n не вызывается."""
        fake = Fake(ok({"done": True}))
        spec = N8nTool("demo_action", "vasya-demo", "демо", {"type": "object", "properties": {}},
                       read_only=False, idempotent=False, requires_confirmation=True,
                       confirm_prompt="Выполнить?")
        reg = ToolRegistry()
        c = client(fake)
        self.addAsyncCleanup(c.close)
        register_n8n_tools(reg, c, Settings(), specs=(spec,))
        ctx = ToolContext("s", "s/1")
        out = await reg.invoke(ToolCall("c1", "demo_action", {}), ctx)
        self.assertEqual(out.status, "confirmation_required")
        self.assertEqual(fake.requests, [])
        out = await reg.invoke(ToolCall("c2", "demo_action", {}), ctx,
                               confirmed=reg.take_confirmation("s", out.pending.id))
        self.assertTrue(out.ok)
        self.assertEqual(len(fake.requests), 1)

    def test_table_paths_valid(self) -> None:
        from server.integrations.n8n import PATH_RE
        for spec in N8N_TOOLS:
            self.assertRegex(spec.path, PATH_RE)
            self.assertTrue(spec.path.startswith("vasya-"))


if __name__ == "__main__":
    unittest.main()
