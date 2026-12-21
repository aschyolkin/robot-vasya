"""Офлайн-проверка microWakeWord. Запускать в окружении тренера, отдельно от API."""
from __future__ import annotations

import argparse
from collections import deque
import json
from pathlib import Path
import resource
import time
import wave


class Detector:
    def __init__(self, model: Path, window: int) -> None:
        from ai_edge_litert.interpreter import Interpreter
        from pymicro_features import MicroFrontend

        self.model = Interpreter(model_path=str(model), num_threads=1)
        self.model.allocate_tensors()
        inp = self.model.get_input_details()[0]
        self.stride = int(inp["shape"][1])
        if not inp["quantization"][0] or not 0 < self.stride <= 16:
            raise ValueError("Ожидается квантованная потоковая модель")
        self.frontend = MicroFrontend()
        self.pending = b""
        self.frames = []
        self.probs = deque(maxlen=window)

    def feed(self, pcm: bytes) -> float:
        import numpy as np
        from test_mww import run_inference  # Из закреплённой версии тренера.

        data = self.pending + pcm
        stop = len(data) // 320 * 320
        self.pending = data[stop:]
        peak = 0.0
        for offset in range(0, stop, 320):
            frame = self.frontend.process_samples(data[offset:offset + 320])
            if frame is None or not len(frame.features):
                continue
            self.frames.append(list(frame.features))
            if len(self.frames) == self.stride:
                prob = run_inference(self.model, np.array(self.frames, dtype=np.float32))
                self.frames.clear()
                self.probs.append(float(prob))
                peak = max(peak, sum(self.probs) / len(self.probs))
        return peak


def evaluate(model: Path, manifest: Path, cutoff: float, window: int, mode: str) -> dict:
    started = time.process_time()
    count = positives = missed = false = startup = 0
    duration = forwarded = 0.0
    detector = None
    for line in manifest.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        wav = manifest.parent / (row.get("wav") or row["audio"])
        wake = row["wake"]
        if type(wake) is not bool:
            raise ValueError("Нужна явная метка wake=true/false")
        with wave.open(str(wav), "rb") as stream:
            if stream.getparams()[:3] != (1, 2, 16000):
                raise ValueError("Ожидается PCM16 mono 16 кГц")
            seconds = stream.getnframes() / 16000
            pcm = stream.readframes(stream.getnframes())
        if detector is None or mode != "continuous":
            detector = Detector(model, window)
            if mode != "cold":
                startup += detector.feed(bytes(64000)) > cutoff
        # Учитываем и позднее срабатывание в пределах 700 мс после записи.
        hit = detector.feed(pcm if mode == "cold" else pcm + bytes(22400)) > cutoff
        count += 1
        positives += wake
        missed += wake and not hit
        false += not wake and hit
        duration += seconds
        if hit:
            forwarded += seconds
    if not duration:
        raise ValueError("Нет аудио")
    return dict(mode=mode, samples=count, positives=positives, missed=missed, false=false,
                startup=startup, audio_s=round(duration, 3),
                asr_s_per_hour=round(3600 * forwarded / duration, 1),
                cpu_s=round(time.process_time() - started, 3),
                peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("--mode", choices=["cold", "warm", "continuous"], default="continuous")
    parser.add_argument("--cutoff", type=float, help="Порог только для этого прогона")
    parser.add_argument("manifest", type=Path, nargs="+")
    args = parser.parse_args()
    config = json.loads(args.model.with_suffix(".json").read_text(encoding="utf-8"))["micro"]
    cutoff = config["probability_cutoff"] if args.cutoff is None else args.cutoff
    if not 0 < cutoff < 1:
        parser.error("Порог должен быть между 0 и 1")
    for manifest in args.manifest:
        result = evaluate(args.model, manifest, cutoff, config["sliding_window_size"], args.mode)
        print(json.dumps(dict(cutoff=cutoff, **result)), flush=True)


if __name__ == "__main__":
    main()
