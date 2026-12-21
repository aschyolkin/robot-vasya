"""Воспроизводимое сравнение ASR. Вывод содержит только агрегаты, без аудио и текста."""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
import json
import math
from pathlib import Path
import platform
import re
import resource
import time
import wave

from protocol.audio import UPLINK_SAMPLE_RATE
from server.providers.mock import MockAsr
from server.providers.sherpa_http import SherpaHttpAsr
from server.providers.tinyasr import TinyAsr
from server.services.asr_fixes import fix_asr_text
from server.services.vad import find_wake_word
from server.services.wake import SherpaWakeDetector

BPS = UPLINK_SAMPLE_RATE * 2
CHUNK = BPS * 60 // 1000


def normalize(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", text.casefold().replace("ё", "е")))


def distance(reference, prediction) -> int:
    previous = list(range(len(prediction) + 1))
    for i, x in enumerate(reference, 1):
        row = [i]
        for j, y in enumerate(prediction, 1):
            row.append(min(row[-1] + 1, previous[j] + 1, previous[j - 1] + (x != y)))
        previous = row
    return previous[-1]


def percentile(values: list[float], fraction: float) -> float | None:
    if values:
        return round(sorted(values)[math.ceil(len(values) * fraction) - 1], 3)
    return None


def ratio(a: float, b: float) -> float | None:
    return round(a / b, 6) if b else None


def load_corpus(path: Path | None) -> list[dict]:
    if path is None:
        # Только контроль вычислений. Заглушка ошибается на второй и третьей записях.
        return [dict(pcm=bytes(BPS), text=text, command=command, wake=wake)
                for text, command, wake in (("Вася, время?", True, True),
                                             ("Вася, включи Docker", True, True),
                                             ("", False, False))]
    rows = []
    for line in path.read_text().splitlines():
        item = json.loads(line)
        if (not isinstance(item.get("text"), str) or not isinstance(item.get("command"), bool)
                or not isinstance(item.get("wake"), bool)):
            raise ValueError("Invalid ASR labels")
        with wave.open(str(path.parent / item["wav"])) as wav:
            if wav.getparams()[:3] != (1, 2, UPLINK_SAMPLE_RATE) or not 0 < wav.getnframes() <= 60 * UPLINK_SAMPLE_RATE:
                raise ValueError("Expected 0-60 s mono PCM16 16 kHz")
            item["pcm"] = wav.readframes(wav.getnframes())
            if len(item["pcm"]) != wav.getnframes() * 2:
                raise ValueError("Truncated WAV")
        rows.append(item)
    if not rows:
        raise ValueError("Empty corpus")
    return rows


def wake_offset(pcm: bytes, detector: SherpaWakeDetector) -> int | None:
    detector.reset()
    for offset in range(0, len(pcm), CHUNK):
        if detector.accept(pcm[offset:offset + CHUNK]):
            return max(0, min(len(pcm), offset + CHUNK) - BPS)
    return None


async def recognize(asr, pcm: bytes) -> tuple[str, float, float]:
    """Возвращает ответ, полное время обработки и ожидание после последнего кадра."""
    start = end = time.perf_counter()
    if getattr(asr, "mode", None) == "live":
        stream = asr.open_stream()
        try:
            for i in range(0, len(pcm), CHUNK):
                chunk = pcm[i:i + CHUNK]
                await asyncio.sleep(max(0, start + (i + len(chunk)) / BPS - time.perf_counter()))
                stream.feed(chunk)
            end = time.perf_counter()
            text = await stream.result()  # Без повторения в recording при ошибке live.
        finally:
            stream.cancel()
    else:
        text = await asr.transcribe(pcm, UPLINK_SAMPLE_RATE)
    finish = time.perf_counter()
    return text, finish - start, finish - end


async def benchmark(asr, rows: list[dict], runs: int, detector=None) -> dict:
    totals = Counter()
    scores = {"raw": Counter(), "fixed": Counter()}
    latencies = []
    cpu_start = time.process_time()
    start = time.perf_counter()
    for _ in range(runs):
        for row in rows:
            pcm = row["pcm"]
            totals["seconds"] += len(pcm) / BPS
            reference = normalize(row["text"])
            offset = wake_offset(pcm, detector) if detector else 0
            totals["gate_false"] += detector is not None and offset is not None and not row["wake"]
            totals["gate_missed"] += offset is None and row["wake"]
            totals["trimmed"] += bool(offset)
            prediction = ""
            if offset is not None:
                totals["asr_seconds"] += (len(pcm) - offset) / BPS
                prediction, processing, latency = await recognize(asr, pcm[offset:])
                totals["processing"] += processing
                latencies.append(latency * 1000)
            totals["missed"] += row["wake"] and not find_wake_word(prediction)
            totals["false"] += not row["wake"] and find_wake_word(prediction)
            totals["words"] += len(reference.split())
            totals["chars"] += len(reference.replace(" ", ""))
            totals["commands"] += row["command"]
            for name, result in (("raw", prediction), ("fixed", fix_asr_text(prediction))):
                result = normalize(result)
                scores[name]["word_errors"] += distance(reference.split(), result.split())
                scores[name]["char_errors"] += distance(reference.replace(" ", ""), result.replace(" ", ""))
                scores[name]["correct"] += row["command"] and result == reference
    hours = totals["seconds"] / 3600
    return {
        "runs": runs, "samples": len(rows), "audio_s": round(totals["seconds"], 3),
        "wall_rtf": ratio(totals["processing"], totals["asr_seconds"]),
        "final_ms": {"p50": percentile(latencies, .5), "p95": percentile(latencies, .95)},
        "asr_s_per_hour": ratio(totals["asr_seconds"], hours),
        "false_wake_per_hour": ratio(totals["false"], hours), "missed_wake": totals["missed"],
        "detector": ({"false_per_hour": ratio(totals["gate_false"], hours),
                      "missed": totals["gate_missed"], "trimmed": totals["trimmed"]} if detector else None),
        "client_cpu_percent": ratio(100 * (time.process_time() - cpu_start), time.perf_counter() - start),
        "client_peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        "accuracy": {name: {"wer": ratio(errors["word_errors"], totals["words"]),
                            "cer": ratio(errors["char_errors"], totals["chars"]),
                            "command_exact": ratio(errors["correct"], totals["commands"])}
                     for name, errors in scores.items()},
    }


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=("mock", "sherpa", "recording", "live"), default="mock")
    parser.add_argument("--url")
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--wake-model", type=Path)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--model")
    parser.add_argument("--quantization")
    parser.add_argument("--threads", type=int)
    args = parser.parse_args()
    if args.runs < 3:
        parser.error("at least three runs required")
    if args.provider == "mock":
        asr = MockAsr(["Вася, время?", "Вася, включи докер", "Вася"])
    elif not args.url or not args.manifest:
        parser.error("--url and --manifest required")
    elif args.provider == "sherpa":
        asr = SherpaHttpAsr(args.url, apply_fixes=False)
    else:
        asr = TinyAsr(args.url, mode=args.provider)
    try:
        detector = SherpaWakeDetector(args.wake_model) if args.wake_model else None
        report = await benchmark(asr, load_corpus(args.manifest), args.runs, detector)
        report.update(provider=args.provider, python=platform.python_version(), machine=platform.machine(),
                      model=args.model, quantization=args.quantization, threads=args.threads)
        print(json.dumps(report, indent=2))
    finally:
        if hasattr(asr, "close"):
            await asr.close()


if __name__ == "__main__":
    asyncio.run(main())
