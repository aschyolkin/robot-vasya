"""Серверные задержки без ASR, микрофона и воспроизведения. Использует реальный API LLM."""
from __future__ import annotations

import asyncio
import json
import time

from protocol import ClientHello
from server.bench.service_latency import CASES
from server.core.config import Settings
from server.core.dialog_controller import CACHEABLE, DialogController
from server.core.handsfree import WAKE_ACKS
from server.providers.factory import build
from server.services.providers import Providers, Reply
from server.services.speech_output import SpeechCache
from server.tools.builtin import register_builtin
from server.tools.registry import ToolRegistry


async def measure(providers: Providers, cfg: Settings, case: str, canned: Reply | None = None) -> None:
    tools = ToolRegistry()
    register_builtin(tools)
    previous = None
    boundary = False
    gaps = []
    first = asyncio.Event()

    async def send_text(raw: str) -> None:
        nonlocal boundary
        if json.loads(raw).get("state") == "sentence_start":
            boundary = True

    async def send_audio(packet: bytes) -> None:
        nonlocal previous, boundary
        now = time.monotonic()
        if previous is not None and boundary:
            gaps.append(round(max(0, (now - previous) * 1000 - c.frame_ms), 1))
        previous = now
        boundary = False
        first.set()
        if case == "abort":
            await asyncio.Event().wait()

    c = DialogController("bench", ClientHello(features={}), providers, cfg,
                         send_text, send_audio, tools=tools)
    try:
        async with asyncio.timeout(45):
            c._start_turn(CASES.get(case, "Вася"), canned)
            if case == "abort":
                await first.wait()
                await c.abort("bench")
            await c.wait_idle()
        events = c.timing.events
        if "failed" in events or not first.is_set():
            raise RuntimeError(f"Ошибка ответа {case}")
        if case == "command" and not any(t.tool == "get_time" for t in tools.audit):
            raise RuntimeError("Пропущен вызов get_time")
        marks = {k: round(events[k][0], 1) for k in ("first_token", "first_sentence", "first_audio",
                 "interrupted", "cache_hit", "cache_miss", "tool_end") if k in events}
        print(json.dumps(dict(case=case, stream=cfg.llm_stream, prefetch=cfg.tts_prefetch,
                              gaps_ms=gaps, **marks)), flush=True)
    finally:
        await c.close()


async def main() -> None:
    cfg = Settings.from_env().model_copy(update=dict(history_enabled=False, memory_enabled=False,
        timing=True, debug_asr_text=False, tts_realtime=True, tts_prefetch=True, llm_stream=True))
    providers = build(cfg.asr_provider, cfg.llm_provider, cfg.tts_provider,
                      asr_url=cfg.asr_url, tts_url=cfg.tts_url, settings=cfg)
    cache = SpeechCache(cfg.tts_cache_bytes, cfg.tts_profile, CACHEABLE)
    providers.speech_cache = cache
    try:
        quick = cfg.model_copy(update={"tts_realtime": False})
        for _ in range(2):
            for reply in WAKE_ACKS:
                await measure(providers, quick, "wake", reply)
        print(json.dumps(cache.stats()), flush=True)
        for n in (2, 3, 4, 5):
            reply = Reply("neutral", ["Раз.", "Два.", "Третья фраза.", "Четыре.", "Пять."][:n])
            for prefetch in (False, True):
                await measure(providers, cfg.model_copy(update={"tts_prefetch": prefetch}), "gap", reply)
        for case in ("question", "long"):
            for stream in (False, True, True, False, False, True):
                await measure(providers, quick.model_copy(update={"llm_stream": stream}), case)
        for case in ("command", "abort"):
            await measure(providers, cfg, case)
    finally:
        for obj in (providers.asr, providers.llm, providers.tts):
            if hasattr(obj, "close"):
                await obj.close()


if __name__ == "__main__":
    asyncio.run(main())
