"""Оценка локального вывода и отмены без динамика. Плеер читает PCM в /dev/null."""

import asyncio
import json
import resource
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from net.audio import DownlinkMeter, TestUplink
from net.audio_io import AudioPlayback


async def measure(repeats: int = 30) -> dict:
    src = TestUplink(20, 24000)
    packets = [packet for packet, _ in src.frames(0.06)]
    src.close()
    player = AudioPlayback(["cat"])
    meter = DownlinkMeter(24000, 20, lambda _: None, player=player, buffer_s=0.06)
    tasks = [asyncio.create_task(player.run()), asyncio.create_task(meter.run())]
    exit_ms, drain_ms = [], []
    cpu = time.process_time()
    try:
        for i in range(repeats):
            for abort in (False, True):
                async with asyncio.timeout(2):
                    started = time.monotonic()
                    for packet in packets:
                        if not meter.feed(packet):
                            raise RuntimeError("Ошибка декодирования")
                    await player.wait_idle()
                    if abort:
                        start_abort = time.monotonic()
                        meter.flush()
                        if not await player.flush():
                            raise RuntimeError("Ошибка остановки")
                        exit_ms.append(1000 * (time.monotonic() - start_abort))
                    else:
                        if not await player.finish():
                            raise RuntimeError("Ошибка вывода")
                        await meter.wait_idle()
                        drain_ms.append(1000 * (time.monotonic() - started))
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        meter.close()

    def summary(values: list[float]) -> dict:
        return dict(n=len(values), p50=round(statistics.median(values), 3),
                    p95=round(sorted(values)[(95 * len(values) - 1) // 100], 3))

    return dict(abort_to_exit_ms=summary(exit_ms), drain_ms=summary(drain_ms),
                cpu_ms=round((time.process_time() - cpu) * 1000, 1),
                rss_peak_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                player_errors=player.errors, dropped=player.dropped, skipped=meter.skipped,
                queue_peak=player.peak_queue, delay_peak_ms=round(meter.peak_delay_ms, 2))


if __name__ == "__main__":
    print(json.dumps(asyncio.run(measure())))
