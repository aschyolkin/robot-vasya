"""Локальная проверка задержек и очереди с настоящим Opus и заглушками провайдеров."""

import asyncio
import json
import math
import platform
import resource
import time

from server.core.dialog_controller import DialogController
from server.providers.mock import MockAsr, MockLlm, MockTts
from server.services.providers import Providers, Reply
from server.tests.helpers import (
    SID,
    FakeTransport,
    client_hello,
    listen,
    settings,
    speech_packets,
)
from server.tests.test_handsfree import FakeVad
from server.tools.builtin import register_builtin
from server.tools.registry import ToolRegistry


def summary(samples: list[float]) -> dict:
    ordered = sorted(samples)
    return {
        "n": len(ordered),
        **{f"p{q}": round(ordered[math.ceil(q * len(ordered) / 100) - 1], 3) for q in (50, 95) if ordered},
    }


async def scenario(name: str, *, overlap: bool = False, length: int = 0, delay_ms: int = 25) -> dict:
    packet = speech_packets(1)[0]
    tool = name == "command"
    wake = name == "wake"
    phrase = "Вася" if wake else ("Вася, время?" if tool else "Вася, привет")
    if name == "repeat":
        phrase = ""
    llm = MockLlm(
        Reply("happy", ["Сейчас."] * (length or (5 if name == "long" else 1))),
        delay=0.003,
        rules=[(("время",), "get_time", {})] if tool else [],
    )
    providers = Providers(
        MockAsr(phrase, delay=0.002),
        llm,
        MockTts(0.18 if length else 0.06, delay=delay_ms / 1000 if length else 0.005),
    )
    cfg = settings(
        timing=True,
        tts_cache_bytes=65536,
        tts_profile="mock-24k",
        tts_prefetch=overlap,
        tts_realtime=bool(length),
        tts_prebuffer_frames=0,
        followup_s=0,
        frame_burst=200,
    )
    registry = ToolRegistry()
    register_builtin(registry)
    vad = FakeVad()
    transport = FakeTransport()
    first = asyncio.Event()
    stamps = []

    async def output(packet):
        stamps.append(time.monotonic())
        first.set()
        if name == "abort":
            await asyncio.Event().wait()

    c = DialogController(
        SID,
        client_hello(),
        providers,
        cfg,
        transport.send_text,
        output,
        vad_factory=lambda: vad,
        tools=registry if tool else None,
    )
    if wake:
        await c.handle_text(listen("start", mode="realtime"))
    delays, gaps = [], []
    errors = 0
    start_cpu = time.process_time()
    try:
        for i in range(1 if length else 21):
            stamps.clear()
            first.clear()
            if wake:
                vad.speech = True
                c.handle_audio(packet)
                vad.speech = False
                vad.next_segments = [bytes(3200)]
                c.handle_audio(packet)
                await c._hear_task
            else:
                await c.handle_text(listen("start", mode="manual"))
                c.handle_audio(packet)
                await c.handle_text(listen("stop"))
            if name == "abort":
                await asyncio.wait_for(first.wait(), 2)
                await c.abort("test")
            else:
                await c.wait_idle()
            marks = c.timing.events
            if not stamps or "failed" in marks or (tool and "tool_end" not in marks):
                errors += 1
                continue
            end = (marks["vad_end"] if wake else marks["listen_end"])[0]
            delays.append(1000 * (stamps[0] - c.timing.start) - end)
            if length:
                gaps.extend(
                    max(0, (stamps[i] - stamps[i - 1]) * 1000 - 60) for i in range(3, len(stamps), 3)
                )
        return {
            "case": name,
            "cold_ms": round(delays[0], 3) if delays else None,
            "warm_ms": summary(delays[1:]),
            "gap_ms": summary(gaps),
            "errors": errors,
            "cache_hits": c._cache.hits,
            "cpu_ms": round(1000 * (time.process_time() - start_cpu), 2),
        }
    finally:
        await c.close()


async def main() -> None:
    cases = [await scenario(name) for name in ("wake", "short", "long", "command", "abort", "repeat")]
    for delay_ms in (25, 100):
        for count in range(2, 6):
            for overlap in (False, True):
                label = f"{delay_ms}ms-{count}-{'ahead' if overlap else 'serial'}"
                cases.append(await scenario(label, overlap=overlap, length=count, delay_ms=delay_ms))
    print(
        json.dumps(
            {
                "python": platform.python_version(),
                "machine": platform.machine(),
                "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                "cases": cases,
            },
            indent=2,
        )
    )
    if any(case["errors"] for case in cases):
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
