"""Стенд для контейнера API. Только синтетические фразы, без БД и управления устройствами."""
from __future__ import annotations

import asyncio
from array import array
import math
import resource
import time

from protocol import ClientHello, encode, Listen, ListenMode, ListenState
from protocol.opus import OpusEncoder
from server.core.config import Settings
from server.core.dialog_controller import DialogController
from server.providers.factory import build
from server.services.vad import only_wake_word
from server.tools.builtin import register_builtin
from server.tools.registry import ToolRegistry

CASES = {
    "wake": "Вася.",
    "question": "Вася, сколько будет два плюс два?",
    "long": "Вася, расскажи про солнечную систему в пяти предложениях.",
    "command": "Вася, который час?",
    "abort": "Вася, посчитай до двадцати.",
}


def summary(values: list[float]) -> dict:
    return {f"p{q}": round(sorted(values)[math.ceil(len(values) * q / 100) - 1], 1)
            for q in (50, 95) if values}


async def main(repeats: int = 4) -> None:
    cfg = Settings.from_env().model_copy(update=dict(history_enabled=False, memory_enabled=False,
                                                    timing=True, debug_asr_text=False, tts_realtime=False, frame_burst=500))
    providers = build(cfg.asr_provider, cfg.llm_provider, cfg.tts_provider,
                      asr_url=cfg.asr_url, tts_url=cfg.tts_url, settings=cfg)
    encoder = OpusEncoder(16000, 60)
    try:
        for case, phrase in CASES.items():
            audio = await providers.tts.synthesize(phrase)
            samples = array("h", audio)
            downsampled = array("h")
            for i in range(0, len(samples) - 2, 3):
                a, b, d = samples[i:i + 3]
                downsampled.extend(((2 * a + b) // 3, (b + 2 * d) // 3))
            pcm = downsampled.tobytes() + bytes(9600)
            frames = [encoder.encode(pcm[i:i + 1920].ljust(1920, b"\0")) for i in range(0, len(pcm), 1920)]
            delays, errors = [], 0
            for iteration in range(repeats + 1):
                first = asyncio.Event()
                tools = ToolRegistry()
                if case == "command":
                    register_builtin(tools)

                async def send_text(raw: str) -> None:
                    pass

                async def send_audio(data: bytes) -> None:
                    first.set()
                    if case == "abort":
                        await asyncio.Event().wait()

                c = DialogController("bench", ClientHello(features={}), providers, cfg,
                                     send_text, send_audio, tools=tools)
                try:
                    async with asyncio.timeout(45):
                        if case == "wake":
                            from server.core.handsfree import WAKE_ACKS
                            start = time.monotonic()
                            text = await providers.asr.transcribe(pcm, 16000)
                            if not only_wake_word(text):
                                raise RuntimeError("wake_miss")
                            c._start_turn(text, WAKE_ACKS[0])
                        else:
                            await c.handle_text(encode(Listen("bench", ListenState.START, ListenMode.MANUAL)))
                            for packet in frames:
                                c.handle_audio(packet)
                            start = time.monotonic()
                            await c.handle_text(encode(Listen("bench", ListenState.STOP)))
                        while not first.is_set():
                            if not c.busy:
                                raise RuntimeError("no_audio")
                            await asyncio.sleep(0.001)
                        elapsed = 1000 * (time.monotonic() - start)
                        if case == "abort":
                            await c.abort("bench")
                        await c.wait_idle()
                        if case == "command" and not any(t.tool == "get_time" for t in tools.audit):
                            raise RuntimeError("tool_miss")
                        if iteration:
                            delays.append(elapsed)
                        else:
                            print(case, "first_ms", round(elapsed, 1), flush=True)
                except Exception as exc:
                    errors += 1
                    print(case, type(exc).__name__, flush=True)
                finally:
                    await c.close()
            print(case, "warm_ms", summary(delays), "n", len(delays), "errors", errors, flush=True)
    finally:
        encoder.close()
        for obj in (providers.asr, providers.llm, providers.tts):
            if hasattr(obj, "close"):
                await obj.close()
    usage = resource.getrusage(resource.RUSAGE_SELF)
    print("bench_cpu_s", round(usage.ru_utime + usage.ru_stime, 2), "rss_kib", usage.ru_maxrss)


if __name__ == "__main__":
    asyncio.run(main())
