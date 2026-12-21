"""DeepSeek-провайдер (server/05): mock HTTP — успех, схема, эмоции, tools, ошибки, ретраи, секреты."""

from __future__ import annotations

import asyncio
import json
import logging
import unittest
from typing import Any

import httpx

from server.providers.deepseek import DeepSeekLlm, LlmError, parse_content
from server.services.providers import ToolResultForLlm, Turn

KEY = "sk-test-secret-0123456789"
TOOLS = [{"type": "function", "function": {"name": "get_time", "description": "время",
                                           "parameters": {"type": "object", "properties": {}}}}]


def completion(content: str | None = None, tool_calls: list | None = None) -> dict[str, Any]:
    msg: dict[str, Any] = {"role": "assistant", "content": content}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return {"choices": [{"index": 0, "message": msg, "finish_reason": "tool_calls" if tool_calls else "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20, "prompt_cache_hit_tokens": 64}}


class Harness:
    def __init__(self, *responses: Any) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        if isinstance(r, int):
            return httpx.Response(r, json={"error": {"message": f"echo {KEY} и текст пользователя"}})
        return httpx.Response(200, json=r)

    def run(self, text: str = "Вася, привет", **kw: Any):
        llm = DeepSeekLlm(KEY, "deepseek-flash", system_prompt="SYS json", retry_delay_s=0,
                          transport=httpx.MockTransport(self.handler))

        async def go():
            try:
                return await llm.answer(text, **kw), llm
            finally:
                await llm.close()
        return asyncio.run(go())

    def body(self, i: int = 0) -> dict[str, Any]:
        return json.loads(self.requests[i].content)


OK = completion(json.dumps({"emotion": "smug", "sentences": ["Привет, кожаный мешок.", "Чего надо?"]},
                           ensure_ascii=False))


class VisionTest(unittest.IsolatedAsyncioTestCase):
    async def test_routing_uses_only_question_no_image_or_history(self):
        h = Harness(completion("describe"))
        llm = DeepSeekLlm(KEY, "deepseek-flash", system_prompt="История",
                          transport=httpx.MockTransport(h.handler))
        self.addAsyncCleanup(llm.close)
        question = "Узнаёшь предмет в моей руке?"
        self.assertEqual(await llm.visual_intent(question), "describe")
        self.assertEqual(h.body()["messages"][1:], [{"role": "user", "content": question}])
        self.assertNotIn("tools", h.body())
        self.assertNotIn("image_url", str(h.body()))

    async def test_image_only_once_without_dialogue_or_tools(self):
        h = Harness(completion("Вижу чашку."), 503)
        llm = DeepSeekLlm(KEY, "deepseek-flash", system_prompt="Секрет истории",
                          transport=httpx.MockTransport(h.handler))
        self.addAsyncCleanup(llm.close)
        self.assertEqual(await llm.describe("Что на столе?", b"jpeg"), "Вижу чашку.")
        self.assertNotIn("tools", h.body())
        self.assertNotIn("Секрет истории", str(h.body()))
        self.assertEqual(h.body()["messages"][1]["content"][1]["image_url"]["url"],
                         "data:image/jpeg;base64,anBlZw==")
        self.assertEqual(llm.usage["prompt_tokens"], 100)
        with self.assertRaises(LlmError):
            await llm.describe("Что видно?", b"jpeg")
        self.assertEqual(len(h.requests), 2)


class DeepSeekTest(unittest.TestCase):
    def test_success_request_shape(self) -> None:
        h = Harness(OK)
        reply, llm = h.run(history=[Turn("Как дела?", "Лучше всех.")])
        self.assertEqual((reply.emotion, reply.sentences), ("smug", ["Привет, кожаный мешок.", "Чего надо?"]))
        req, body = h.requests[0], h.body()
        self.assertEqual(str(req.url), "https://api.deepseek.com/chat/completions")
        self.assertEqual(req.headers["authorization"], f"Bearer {KEY}")
        self.assertEqual(body["model"], "deepseek-flash")
        self.assertEqual(body["reasoning_effort"], "none")
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertNotIn("tools", body)
        roles = [m["role"] for m in body["messages"]]
        self.assertEqual(roles, ["system", "user", "assistant", "user"])
        self.assertEqual(body["messages"][-1]["content"], "Вася, привет")
        self.assertEqual(llm.usage, {"requests": 1, "prompt_tokens": 100, "completion_tokens": 20,
                                     "cache_hit_tokens": 64})

    def test_unknown_emotion_and_limits(self) -> None:
        reply = parse_content(json.dumps({"emotion": "furious", "sentences": ["а"] * 10 + [" ", 5]}))
        self.assertEqual(reply.emotion, "neutral")
        self.assertEqual(len(reply.sentences), 6)

    def test_directions_follow_original_sentence_indices(self) -> None:
        hint = {"emotion": "smug", "gesture": "cross", "intensity": 0.6}
        reply = parse_content(json.dumps({"sentences": ["", "Да.", 5, "Нет.", "Ещё?"],
                                          "directions": [None, hint, None, dict(hint, id=777)]}))
        self.assertEqual(reply.sentences, ["Да.", "Нет.", "Ещё?"])
        self.assertEqual(reply.directions, [hint, {"emotion": "neutral", "gesture": "none",
                                                   "intensity": 0}, None])
        for invalid in (42, {}, "nod", [None]):
            with self.subTest(invalid=invalid):
                reply = parse_content(json.dumps({"sentences": ["Да."], "directions": invalid}))
                self.assertEqual(reply.sentences, ["Да."])
                self.assertFalse(reply.tool_calls)

    def test_invalid_schema(self) -> None:
        for content in ('{"emotion": "happy"}', '{"sentences": "не список"}', "", "   ", None):
            with self.subTest(content=content), self.assertRaises(LlmError):
                parse_content(content)
        # не JSON вообще — речь как есть, не команда
        self.assertEqual(parse_content("Просто текст.").sentences, ["Просто текст."])

    def test_tool_calls(self) -> None:
        call = [{"id": "call_1", "type": "function", "function": {"name": "get_time", "arguments": "{}"}},
                {"id": "call_2", "type": "function", "function": {"name": "os_system", "arguments": "{bad"}}]
        h = Harness(completion(None, call))
        reply, _ = h.run(tools=TOOLS)
        self.assertEqual([(r.id, r.name, r.arguments) for r in reply.tool_calls],
                         [("call_1", "get_time", {}), ("call_2", "os_system", "{bad")])
        self.assertEqual(h.body()["tools"], TOOLS)
        self.assertEqual(h.body()["tool_choice"], "auto")

    def test_tool_calls_ignored_without_tools(self) -> None:
        call = [{"id": "c", "type": "function", "function": {"name": "get_time", "arguments": "{}"}}]
        h = Harness(completion(json.dumps({"emotion": "neutral", "sentences": ["Ок."]}), call))
        reply, _ = h.run(tools=[])
        self.assertEqual((reply.tool_calls, reply.sentences), ([], ["Ок."]))

    def test_tool_results_in_context(self) -> None:
        h = Harness(OK)
        h.run(tools=TOOLS, tool_results=[ToolResultForLlm("call_1", "get_time", True, '{"time": "15:00"}', "{}")])
        msgs = h.body()["messages"]
        self.assertEqual(msgs[-2]["tool_calls"][0]["id"], "call_1")
        self.assertEqual(msgs[-2]["tool_calls"][0]["function"], {"name": "get_time", "arguments": "{}"})
        self.assertEqual(msgs[-1]["role"], "tool")
        self.assertEqual(msgs[-1]["tool_call_id"], "call_1")

    def test_retry_once_on_temporary(self) -> None:
        for first in (429, 500, 503, httpx.ReadTimeout("t"), httpx.ConnectError("c")):
            with self.subTest(first=first):
                h = Harness(first, OK)
                reply, _ = h.run()
                self.assertEqual(reply.emotion, "smug")
                self.assertEqual(len(h.requests), 2)

    def test_no_retry_on_client_errors(self) -> None:
        for status in (400, 401, 402, 403, 422):
            with self.subTest(status=status):
                h = Harness(status)
                with self.assertRaises(LlmError):
                    h.run()
                self.assertEqual(len(h.requests), 1)

    def test_gives_up_after_second_failure(self) -> None:
        h = Harness(500, 503)
        with self.assertRaises(LlmError):
            h.run()
        self.assertEqual(len(h.requests), 2)

    def test_no_secrets_in_logs_or_errors(self) -> None:
        h = Harness(401)
        with self.assertLogs("server.providers.deepseek", logging.DEBUG) as logs, \
                self.assertRaises(LlmError) as err:
            h.run("секретная фраза пользователя")
        text = " ".join(logs.output) + str(err.exception)
        self.assertNotIn(KEY, text)
        self.assertNotIn("секретная фраза", text)
        self.assertNotIn("SYS json", text)

    def test_cancellation(self) -> None:
        async def slow(request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(10)
            return httpx.Response(200, json=OK)

        async def go():
            llm = DeepSeekLlm(KEY, "deepseek-flash", system_prompt="SYS", transport=httpx.MockTransport(slow))
            task = asyncio.create_task(llm.answer("привет"))
            await asyncio.sleep(0.05)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            await llm.close()
        asyncio.run(go())

    def test_requires_key_and_model(self) -> None:
        with self.assertRaises(SystemExit):
            DeepSeekLlm("", "deepseek-flash", system_prompt="x")
        with self.assertRaises(SystemExit):
            DeepSeekLlm(KEY, "", system_prompt="x")

    def test_prompt_file_mentions_json_and_markup(self) -> None:
        llm = DeepSeekLlm(KEY, "deepseek-flash")
        self.assertIn("JSON", llm.system_prompt)
        self.assertIn("[пауза]", llm.system_prompt)
        asyncio.run(llm.close())



LEAK = ('{"emotion": "neutral", "sentences": ["Секунду, не суетись."]}\n\n<｜｜DSML｜｜ calls>\n'
        '<｜｜DSML｜｜ invoke name="get_weather">\n'
        '<｜｜DSML｜｜ parameter name="day" string="true">tomorrow</｜｜DSML｜｜ parameter>\n'
        '<｜｜DSML｜｜ parameter name="n" string="false">3</｜｜DSML｜｜ parameter>\n'
        '</｜｜DSML｜｜ invoke>\n</｜｜DSML｜｜ calls>')     # реальный ответ DeepSeek 2026-11-10 (+ параметр n)


class LeakedToolCallTest(unittest.TestCase):
    def test_dsml_as_word_is_not_markup(self) -> None:
        content = json.dumps({"sentences": ["Расскажу про DSML."]})
        reply, _ = Harness(completion(content)).run(tools=TOOLS)
        self.assertEqual(reply.sentences, ["Расскажу про DSML."])
        self.assertFalse(reply.tool_calls)

    def test_dsml_inside_direction_cannot_call_tool_or_interrupt_speech(self) -> None:
        content = json.dumps({"sentences": ["Да."], "directions": [
            {"emotion": "happy", "gesture": LEAK, "intensity": 1}]})
        reply, _ = Harness(completion(content)).run(tools=TOOLS)
        self.assertEqual(reply.sentences, ["Да."])
        self.assertEqual(reply.directions, [{"emotion": "neutral", "gesture": "none", "intensity": 0}])
        self.assertFalse(reply.tool_calls)

    def test_dsml_in_content_becomes_tool_call(self) -> None:
        reply, _ = Harness(completion(LEAK)).run("Вася, какая погода завтра?", tools=TOOLS)
        self.assertEqual(reply.sentences, [])                      # «Секунду…» и разметку не озвучиваем
        self.assertEqual([(c.name, c.arguments) for c in reply.tool_calls],
                         [("get_weather", {"day": "tomorrow", "n": 3})])

    def test_dsml_without_tools_or_unparsable_is_error(self) -> None:
        for content, kw in ((LEAK, {}), ('{"sentences": ["a"]} <｜DSML｜ calls>', {"tools": TOOLS})):
            with self.assertRaises(LlmError):
                Harness(completion(content)).run(**kw)


if __name__ == "__main__":
    unittest.main()
