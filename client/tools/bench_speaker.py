"""Тест динамика на S905 с PulseAudio. Измеряет тон в памяти, не сохраняет звук."""
import argparse
import asyncio
from array import array
import math
from pathlib import Path
import statistics
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from net.audio_io import AudioPlayback, playback_command


async def measure(count: int, source: str, sink: str) -> None:
    # 10 мс, 16 кГц. Сохраняем только амплитуду на тестовой частоте 1 кГц.
    basis = [complex(math.cos(i * math.pi / 8), math.sin(i * math.pi / 8)) for i in range(160)]
    frames = []
    recorder = await asyncio.create_subprocess_exec(
        "parec", "--raw", "--format=s16le", "--rate=16000", "--channels=1",
        "--latency-msec=20", "-d", source, stdout=asyncio.subprocess.PIPE)

    async def levels():
        while True:
            samples = array("h", await recorder.stdout.readexactly(320))
            amplitude = abs(sum(v * w for v, w in zip(samples, basis))) / 80
            frames.append((time.monotonic(), amplitude))

    player = AudioPlayback(playback_command(sink, 24000))
    tasks = [asyncio.create_task(levels()), asyncio.create_task(player.run())]
    tone = array("h", (int(1700 * math.sin(math.pi * i / 12)) for i in range(1440))).tobytes()
    try:
        await asyncio.sleep(0.5)
        for _ in range(count):
            frames.clear()
            await asyncio.sleep(0.25)
            if len(frames) < 10:
                raise RuntimeError("Нет сигнала микрофона")
            background = statistics.median(v for _, v in frames)
            start = time.monotonic()
            for _ in range(13):
                player.feed(tone)
                await asyncio.sleep(0.06)
            abort = time.monotonic()
            await player.flush()
            elapsed = time.monotonic() - abort
            await asyncio.sleep(0.5)
            signal = statistics.median(v for t, v in frames if start + 0.3 < t < abort)
            if signal < max(10, background * 5):
                print("invalid low_snr")
                continue
            threshold = max(signal * 0.2, background * 3)
            onset = next(t for t, v in frames if t >= start and v >= threshold)
            # Тишина в течение пяти блоков подряд исключает одиночные провалы.
            tail = [(t, v) for t, v in frames if t >= abort]
            quiet = next((t for i, (t, _) in enumerate(tail[:-4])
                          if all(v < threshold for _, v in tail[i:i + 5])), None)
            print("onset_ms", round(1000 * (onset - start)), "exit_ms", round(1000 * elapsed, 1),
                  "quiet_ms", round(1000 * (quiet - abort)) if quiet else "timeout", flush=True)
        print("errors", player.errors, "dropped", player.dropped)
    finally:
        for task in tasks:
            task.cancel()
        if recorder.returncode is None:
            recorder.terminate()
        await asyncio.gather(*tasks, return_exceptions=True)
        await recorder.wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=5, choices=range(1, 31))
    parser.add_argument("--source", default="usb_in")
    parser.add_argument("--sink", default="alsa:vasya_speaker")
    args = parser.parse_args()
    asyncio.run(measure(args.count, args.source, args.sink))
