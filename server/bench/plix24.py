"""PLiX small_ru на обучении и непрерывных контрольных потоках этапа 24."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import resource
import sys
import time

import numpy as np
from plixkws.backbone import Backbone
from plixkws.protonet import ProtoNet
import torch

from oww_train import read_audio

RATE = 16000
HOP = 2560
BATCH = 128


def embed(net: Backbone, audio: np.ndarray) -> torch.Tensor:
    batches = []
    for i in range(0, len(audio), BATCH):
        pcm = torch.from_numpy(audio[i:i + BATCH].copy()).float() / 32768
        batches.append(net(pcm[:, None]))
    return torch.cat(batches)


def stream(manifest: Path) -> tuple[np.ndarray, list[bool], list[int]]:
    chunks = [np.zeros(2 * RATE, np.int16)]
    labels, lengths = [], []
    for line in manifest.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if type(row["wake"]) is not bool:
            raise ValueError("Нужна метка wake")
        pcm = read_audio(manifest.parent / (row.get("wav") or row["audio"]))
        chunks.extend([pcm, np.zeros(11200, np.int16)])
        labels.append(row["wake"])
        lengths.append(len(pcm))
    return np.concatenate(chunks), labels, lengths


def support(net: Backbone, data: Path) -> tuple[torch.Tensor, torch.Tensor]:
    audio, labels, _ = stream(data / "mww/control/train.jsonl")
    if any(labels):
        raise ValueError("В фоне не должно быть обращений")
    background = np.lib.stride_tricks.sliding_window_view(audio, RATE)[::3840]
    neg = embed(net, background)
    rng = np.random.default_rng(24)
    root = data / "mww-training/pilot/training/output/ru_vasya"
    groups = []
    for group in ("negative_train", "positive_train"):
        scenes = []
        for path in sorted((root / group).glob("*.wav")):
            wav = read_audio(path)
            active = np.flatnonzero(np.abs(wav.astype(float)) > 200)
            if not active.size:
                continue
            word = wav[max(0, active[0] - 320):active[-1] + 320][:RATE]
            for k in range(3):
                start = rng.integers(len(audio) - RATE)
                scene = audio[start:start + RATE].copy()
                offset = rng.integers(RATE - len(word) + 1)
                if k == 0:
                    scene.fill(0)
                if k == 1:
                    scene[:offset] = 0
                scene[offset:offset + len(word)] = word * rng.uniform(.25, 1)
                scenes.append(scene)
        groups.append(embed(net, np.stack(scenes)))
    print("support", len(neg), *(len(g) for g in groups), file=sys.stderr)
    return torch.cat([neg, groups[0]]), groups[1]


def fit(neg: torch.Tensor, pos: torch.Tensor) -> torch.nn.Module:
    head = torch.nn.Linear(pos.shape[1], 1)
    optimizer = torch.optim.AdamW(head.parameters(), lr=.005)
    target = torch.cat([torch.zeros(128), torch.ones(128)])
    weight = 2 - target
    for _ in range(800):
        batch = torch.cat([v[torch.randint(len(v), (128,))] for v in (neg, pos)])
        loss = torch.nn.functional.binary_cross_entropy_with_logits(
            head(batch).flatten(), target, weight=weight)
        optimizer.zero_grad()
        loss.backward()
        optimizer.step()
    return head.eval()


@torch.inference_mode()
def evaluate(net: Backbone, prototypes: torch.Tensor, head: torch.nn.Module, manifest: Path) -> None:
    cpu = time.process_time()
    pcm, labels, lengths = stream(manifest)
    windows = np.lib.stride_tricks.sliding_window_view(pcm, RATE)[::HOP]
    x = embed(net, windows)
    d_neg, d_pos = torch.cdist(x, prototypes).square().T
    ratio = d_neg / (d_neg + d_pos)
    linear = head(x).flatten().sigmoid()
    # Оценка относится к тому WAV (с паузой), где закончилось окно.
    bounds = np.cumsum([2 * RATE] + [n + 11200 for n in lengths])
    stops = (bounds - RATE) // HOP + 1
    elapsed = time.process_time() - cpu
    for name, scores, cutoffs in (
        ("proto", ratio, (.5, .55, .6, .65, .7)),
        ("linear", linear, (.5, .8, .9, .99)),
    ):
        startup = scores[:stops[0]].max().item()
        peaks = np.array([scores[a:b].max().item() for a, b in zip(stops, stops[1:])])
        for cutoff in cutoffs:
            hit = peaks > cutoff
            missed = np.flatnonzero(~hit & labels).tolist()
            print(json.dumps(dict(model=name, manifest=manifest.name, cutoff=cutoff,
                                  samples=len(labels), positives=sum(labels),
                                  missed=len(missed), missed_indices=missed,
                                  false=int(sum(hit & np.logical_not(labels))),
                                  startup=startup > cutoff, audio_s=sum(lengths) / RATE,
                                  forwarded_s=np.dot(hit, lengths) / RATE,
                                  cpu_s=round(elapsed, 3),
                                  peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)),
                  flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("--runs", type=int, default=3)
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("Нужен хотя бы один прогон")
    data = args.data
    torch.set_num_threads(2)
    torch.manual_seed(24)
    model = ProtoNet(Backbone("small"))
    model.load_state_dict(torch.load(data / "plix/small_ru_model.pt", map_location="cpu", weights_only=True))
    net = model.backbone.eval().to(memory_format=torch.channels_last)
    with torch.no_grad():
        neg, pos = support(net, data)
        prototypes = torch.stack([neg.mean(dim=0), pos.mean(dim=0)])
    head = fit(neg, pos)
    control = data / "oleg-models/control"
    for _ in range(args.runs):
        evaluate(net, prototypes, head, data / "mww/control/silero.jsonl")
        for stem in ("vasya", "other_names", "golos40", "eval"):
            evaluate(net, prototypes, head, control / f"{stem}.jsonl")


if __name__ == "__main__":
    main()
