"""Два одинаковых ответа с заданными задержками. HTTP-транспорт работает в памяти."""

import asyncio
import json

import httpx

from server.bench.dialog_bench import summary
from server.core.dialog_controller import DialogController
from server.providers.deepseek import DeepSeekLlm
from server.providers.mock import MockAsr, MockTts
from server.services.providers import Providers
from server.tests.helpers import (
    SID,
    FakeTransport,
    client_hello,
    listen,
    settings,
    speech_packets,
)

PARTS = (
    (0.02, '{"emotion":"happy","directions":[],"sentences":["Пер'),
    (0.03, 'вая фраза.",'),
    (0.08, '"Вторая фраза."]}'),
)


class TimedStream(httpx.AsyncByteStream):
    async def __aiter__(self):
        for delay, fragment in PARTS:
            await asyncio.sleep(delay)
            chunk = {"choices": [{"delta": {"content": fragment}}]}
            yield ("data: " + json.dumps(chunk) + "\n\n").encode()
        yield b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'


async def serve(request: httpx.Request) -> httpx.Response:
    if json.loads(request.content)["stream"]:
        return httpx.Response(200, stream=TimedStream())
    await asyncio.sleep(sum(delay for delay, _ in PARTS))
    message = {"content": "".join(text for _, text in PARTS)}
    return httpx.Response(200, json={"choices": [{"message": message}]})


async def measure(stream: bool) -> dict:
    llm = DeepSeekLlm("example", "mock", system_prompt="json", transport=httpx.MockTransport(serve))
    cfg = settings(timing=True, llm_stream=stream, tts_prefetch=True)
    t = FakeTransport()
    c = DialogController(
        SID,
        client_hello(),
        Providers(MockAsr(), llm, MockTts(0.06, delay=0.005)),
        cfg,
        t.send_text,
        t.send_bytes,
    )
    results = {name: [] for name in ("first_token", "first_sentence", "first_audio", "llm_end")}
    packet = speech_packets(1)[0]
    try:
        for i in range(20):
            await c.handle_text(listen("start", mode="manual"))
            c.handle_audio(packet)
            await c.handle_text(listen("stop"))
            await c.wait_idle()
            marks = c.timing.events
            if len(t.audio) != 2 * (i + 1) or "failed" in marks:
                raise RuntimeError("Нарушена доставка ответа")
            for name, items in results.items():
                if name in marks:
                    items.append(marks[name][0] - marks["listen_end"][0])
        return {k: summary(v) for k, v in results.items()}
    finally:
        await c.close()
        await llm.close()


async def main() -> None:
    print(json.dumps({"full": await measure(False), "stream": await measure(True)}, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
