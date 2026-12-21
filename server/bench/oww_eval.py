"""Непрерывный прогон openWakeWord на тех же WAV и паузах, что в mww_eval."""
from __future__ import annotations

import argparse
from collections import deque
import json
from pathlib import Path
import resource
import time
import wave

import numpy as np
from openwakeword import Model


class Detector:
    def __init__(self, model: Path, window: int, stock: bool = False) -> None:
        self.name = model.stem
        self.net = Model(wakeword_models=[str(model)], inference_framework=model.suffix[1:], ncpu=1)
        if not stock:
            # В ревизии 368c037 utils.py:397 используются только n_samples + 480
            # отсчётов. В стенде всегда подаём 1280 и не копируем 10 с истории.
            self.net.preprocessor.raw_data_buffer = deque(maxlen=1280 + 480)
        self.pending = b""
        self.probs = deque(maxlen=window)

    def feed(self, pcm: bytes) -> float:
        # 80 мс PCM16. Оставшиеся отсчёты принадлежат началу следующего блока.
        data = self.pending + pcm
        stop = len(data) // 2560 * 2560
        self.pending = data[stop:]
        peak = 0.0
        for frame in np.frombuffer(data[:stop], dtype="<i2").reshape(-1, 1280):
            self.probs.append(float(self.net.predict(frame)[self.name]))
            peak = max(peak, sum(self.probs) / len(self.probs))
        return peak


def evaluate(model: Path, manifest: Path, window: int, cutoffs: list[float], stock: bool) -> None:
    np.random.seed(24)
    detector = Detector(model, window, stock)
    startup = detector.feed(bytes(64000))
    rows = []
    cpu = time.process_time()
    for line in manifest.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if type(row["wake"]) is not bool:
            raise ValueError("Нужна явная метка wake=true/false")
        path = manifest.parent / (row.get("wav") or row["audio"])
        with wave.open(str(path), "rb") as stream:
            if stream.getparams()[:3] != (1, 2, 16000):
                raise ValueError("Ожидается PCM16 mono 16 кГц")
            count = stream.getnframes()
            pcm = stream.readframes(count)
        rows.append((row["wake"], detector.feed(pcm + bytes(22400)), count))
    if not rows:
        raise ValueError("Нет примеров")
    cpu = time.process_time() - cpu
    total = sum(n for _, _, n in rows)
    for threshold in cutoffs:
        missed = [i for i, (wake, p, _) in enumerate(rows) if wake and p <= threshold]
        false = sum(not wake and p > threshold for wake, p, _ in rows)
        forwarded = sum(n for _, p, n in rows if p > threshold)
        print(json.dumps(dict(model=model.name, manifest=manifest.name, cutoff=threshold, window=window,
                              stock=stock,
                              samples=len(rows), positives=sum(row[0] for row in rows),
                              missed=len(missed), missed_indices=missed, false=false,
                              startup=startup > threshold, audio_s=round(total / 16000, 3),
                              asr_s_per_hour=round(3600 * forwarded / total, 1),
                              cpu_s=round(cpu, 3), peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)),
              flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("manifest", type=Path, nargs="+")
    parser.add_argument("--window", type=int, default=1)
    parser.add_argument("--stock", action="store_true", help="Не сокращать буфер входного PCM")
    parser.add_argument("--cutoff", type=float, action="append")
    args = parser.parse_args()
    cutoffs = args.cutoff or [0.5]
    if args.window < 1 or any(not 0 < c < 1 for c in cutoffs):
        parser.error("Окно должно быть положительным, порог между 0 и 1")
    for manifest in args.manifest:
        evaluate(args.model, manifest, args.window, cutoffs, args.stock)


if __name__ == "__main__":
    main()
