"""Офлайн-замер детекторов на подмножестве WAV Silero с рабочим размером пакета."""
import argparse
import json
import resource
import statistics
import time
import wave
from pathlib import Path

from edge_models import GigaWake, LiveWake


def run(name: str, root: Path) -> None:
    cls, threshold = (GigaWake, 0.5) if name == "gigaedge" else (LiveWake, 0.1)
    start = time.monotonic()
    detector = cls(root)
    load = time.monotonic() - start
    rows = []
    for index in (0, 2, 6, 11, 26, 27, 28, 29, 31, 32, 33, 37):
        with wave.open(str(root / f"silero{index}.wav")) as f:
            if f.getparams()[:3] != (1, 2, 16000):
                raise ValueError("Нужна запись PCM16 mono 16000")
            rows.append(f.readframes(f.getnframes()) + bytes(22400))
    for _ in range(3):
        detector.reset()
        elapsed, hits = [], []
        pending = b""
        cpu = time.process_time()
        for pcm in rows:
            pending += pcm
            peak = 0
            for offset in range(0, len(pending) - 1919, 1920):
                frame = pending[offset:offset + 1920]
                t = time.monotonic()
                peak = max(peak, detector.feed(frame))
                elapsed.append(1000 * (time.monotonic() - t))
            pending = pending[len(pending) // 1920 * 1920:]
            hits.append(peak > threshold)
        print(json.dumps(dict(name=name, load_s=round(load, 3), missed=8 - sum(hits[:8]),
                              extra=sum(hits[8:]), cpu_pct=round((time.process_time() - cpu) / (.06 * len(elapsed)) * 100, 2),
                              p95_ms=round(statistics.quantiles(elapsed, n=100)[94], 2),
                              max_ms=round(max(elapsed), 2), over=sum(t > 60 for t in elapsed),
                              frames=len(elapsed), rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)),
              flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", choices=["gigaedge", "livekit"])
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    run(args.name, args.root)
