"""Стенд GigaEdge ASR и конца реплики. Использует признаки SDK из edge24."""
import argparse
import json
import time
import resource
from pathlib import Path

import numpy as np
import onnxruntime as ort

from server.bench.edge24 import GE, CONTROL, TESTS, features, read_set
from server.services.vad import find_wake_word


def session(name: str, threads: int) -> ort.InferenceSession:
    options = ort.SessionOptions()
    options.intra_op_num_threads = threads
    options.inter_op_num_threads = 1
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    return ort.InferenceSession(str(GE / "weights" / name), options, providers=["CPUExecutionProvider"])


def asr() -> None:
    net = session("asr/model/model.onnx", 4)
    vocab = (GE / "weights/asr/model/vocab.txt").read_text().splitlines()
    for path in TESTS:
        missed, false = [], []
        started = time.process_time()
        for i, (pcm, wake) in enumerate(read_set(path)):
            mel = features(pcm, asr=True)
            if len(mel) > 2500:
                raise ValueError("Для длинных фраз нужно деление на блоки")
            logits, = net.run(None, {"audio_signal": mel.T[None], "length": np.array([len(mel)], np.int64)})
            text = "".join(vocab[j] for j in logits.argmax(axis=1) if vocab[j] != "<blk>")
            hit = find_wake_word(text)
            if wake != hit:
                (missed if wake else false).append(i)
        print(json.dumps(dict(dataset=path.stem, missed=missed, false=false, cpu=time.process_time() - started,
                              rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)), flush=True)


def decision_times(cases: list) -> dict:
    """Решения внутри речи и в промежутках независимо от обрезки аудио моделью."""
    early = late = missing = 0
    for segments, turns in cases:
        ticks = [s.emitted for s in segments]
        for i, (start, end) in enumerate(turns):
            early += any(start < t < end - 60 for t in ticks)
            if i + 1 < len(turns):
                late += not any(end - 60 <= t <= turns[i + 1][0] for t in ticks)
            else:
                missing += not any(t >= end - 60 for t in ticks)
    return {"early": early, "no_decision_between": late, "missing_final": missing}


def endpoint(cutoff: float, reference: Path | None) -> None:
    from server.bench.asr_endpoint import Detection, evaluate, run_vad, silero_controls

    net = session("eou/model/eou.onnx", 1)
    rows = silero_controls(CONTROL)
    cases = []
    started = time.process_time()
    for row in rows:
        pcm = np.frombuffer(row["pcm"] + bytes(32000), "<i2")
        x = features(pcm)
        first = None
        segments = []
        h = c = np.zeros((2, 1, 128), np.float32)
        for step, chunk in enumerate(x[:len(x) // 10 * 10].reshape(-1, 1, 1, 640)):
            end, vad, h, c = net.run(None, {"input": chunk, "h0": h, "c0": c})
            emitted = step * 100 + 150  # Первым 10 окнам нужно 110 мс, вход по 50 мс.
            if vad.item() >= .5 and first is None:
                first = step * 100
            if end.item() >= cutoff and first is not None:
                segments.append(Detection(first, emitted, emitted))
                first = None
                h = c = np.zeros_like(h)
        cases.append((segments, row["turns_ms"]))
    groups = {key: evaluate([case for row, case in zip(rows, cases) if row["group"] == key])
              for key in sorted({row["group"] for row in rows})}
    report = dict(cutoff=cutoff, all=evaluate(cases), groups=groups, cpu=time.process_time() - started,
                  rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, decisions=decision_times(cases))
    if reference:
        silero = run_vad(reference, rows, 700)
        report["silero_decisions"] = decision_times(silero)
        report["silero"] = evaluate(silero)
    print(json.dumps(report))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["asr", "endpoint"])
    parser.add_argument("--cutoff", type=float, default=0.5)
    parser.add_argument("--reference", type=Path, help="Silero VAD этапа 20")
    args = parser.parse_args()
    if args.action == "asr":
        asr()
    elif 0 < args.cutoff < 1:
        endpoint(args.cutoff, args.reference)
    else:
        parser.error("Порог от 0 до 1")
