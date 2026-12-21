"""Локальное обучение классификатора и потоковая проверка LiveKit WakeWord v2."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import resource
import time

import numpy as np

from oww_train import contextual, read_audio


def train(model: Path, root: Path, background: Path) -> None:
    if not os.environ.get("LIVEKIT_WAKEWORD_ENCODERS"):
        raise ValueError("Укажите локальный каталог LIVEKIT_WAKEWORD_ENCODERS")
    import torch
    from livekit.wakeword_train.encoders import load_pretrained
    from livekit.wakeword_train.export import export_streaming

    torch.manual_seed(24)
    torch.set_num_threads(2)
    detector = load_pretrained("standard").bake("вася").eval()

    class Features:
        @torch.no_grad()
        def embed_clips(self, clips: np.ndarray, **kwargs: int) -> np.ndarray:
            # Как в context, окно 2 с даёт 16 последних векторов, 10 с - 116.
            batches = []
            for block in torch.from_numpy(clips).split(16):
                enc = detector.encoder(block.float() / 32768)
                batches.append(detector.norm(enc[:, 9:]).numpy())
            return np.concatenate(batches)

    data = contextual(Features(), root, background, np.random.default_rng(24))
    neg, pos = (torch.from_numpy(data[key]) for key in ("negative_train", "positive_train"))
    head = detector.head.train()
    optimizer = torch.optim.AdamW(head.parameters(), lr=0.0003)
    labels = torch.repeat_interleave(torch.tensor([0., 1.]), 64)
    loss_fn = torch.nn.BCEWithLogitsLoss(pos_weight=torch.tensor(0.5))
    for step in range(300):
        batch = torch.cat([x[torch.randint(len(x), (64,))] for x in (neg, pos)])
        optimizer.zero_grad()
        loss = loss_fn(head(batch), labels)
        loss.backward()
        optimizer.step()
        if (step + 1) % 50 == 0:
            print(step + 1, loss.item(), flush=True)
    export_streaming(detector.eval(), model)


def evaluate(model: Path, manifest: Path) -> None:
    from livekit.wakeword import WakeWordModel
    from onnxruntime import SessionOptions

    options = SessionOptions()
    options.intra_op_num_threads = options.inter_op_num_threads = 1
    # Клиент сам подаёт 2 с тишины и переносит неполный кадр между WAV.
    net = WakeWordModel(models=[model], sess_options=options)
    rows = []
    start = time.process_time()
    for line in manifest.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if type(row["wake"]) is not bool:
            raise ValueError("Нужна метка wake=true/false")
        audio = read_audio(manifest.parent / (row.get("wav") or row["audio"]))
        peak = net.predict(np.pad(audio, (0, 11200)))[model.stem]
        rows.append((row["wake"], peak, len(audio)))
    cpu = time.process_time() - start
    total = sum(n for _, _, n in rows)
    if not total:
        raise ValueError("Нет аудио")
    for cutoff in (0.005, 0.01, 0.1, 0.3, 0.5, 0.8, 0.9, 0.99):
        missed = [i for i, (wake, p, _) in enumerate(rows) if wake and p <= cutoff]
        false = [i for i, (wake, p, _) in enumerate(rows) if not wake and p > cutoff]
        forwarded = sum(n for _, p, n in rows if p > cutoff)
        print(json.dumps(dict(
            model=model.name, manifest=manifest.name, cutoff=cutoff, samples=len(rows),
            positives=sum(w for w, _, _ in rows), missed=len(missed), missed_indices=missed,
            false=len(false), false_indices=false, audio_s=round(total / 16000, 3),
            audio_samples=total, asr_samples=forwarded,
            asr_s_per_hour=round(3600 * forwarded / total, 1), cpu_s=round(cpu, 3),
            peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        )), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(required=True, dest="mode")
    training = modes.add_parser("train")
    training.add_argument("model", type=Path)
    training.add_argument("root", type=Path)
    training.add_argument("background", type=Path)
    testing = modes.add_parser("eval")
    testing.add_argument("model", type=Path)
    testing.add_argument("manifest", type=Path, nargs="+")
    args = parser.parse_args()
    if args.mode == "train":
        train(args.model, args.root, args.background)
    else:
        for path in args.manifest:
            evaluate(args.model, path)


if __name__ == "__main__":
    main()
