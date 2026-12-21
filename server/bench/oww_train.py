"""Небольшой CPU-прогон openWakeWord на обучающих WAV этапа 24."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import wave

import numpy as np


def clips(root: Path, group: str, rng: np.random.Generator) -> np.ndarray:
    """Одинаково дополняем оба класса до двух секунд для 16 окон openWakeWord."""
    files = sorted((root / group).glob("*.wav"))
    if not files:
        raise ValueError(f"Нет WAV в {group}")
    batch = np.zeros((len(files), 32000), dtype=np.int16)
    for i, path in enumerate(files):
        with wave.open(str(path), "rb") as audio:
            if audio.getparams()[:3] != (1, 2, 16000) or audio.getnframes() != 24000:
                raise ValueError("Нужны окна PCM16 mono 16 кГц длиной 1,5 с из mww_mix.py")
            start = rng.integers(0, 8001)
            batch[i, start:start + 24000] = np.frombuffer(audio.readframes(24000), dtype="<i2")
    return batch


def read_audio(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as stream:
        if stream.getparams()[:3] != (1, 2, 16000):
            raise ValueError("Ожидается PCM16 mono 16 кГц")
        return np.frombuffer(stream.readframes(stream.getnframes()), dtype="<i2")


def contextual(frontend, root: Path, background: Path, rng: np.random.Generator) -> dict:
    """Дополнительный опыт. Обращения ближе к концу окна, фон в обоих классах."""
    pieces = []
    for line in background.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if row["wake"] is not False:
            raise ValueError("В фоне не должно быть обращений")
        pieces.extend([read_audio(background.parent / row["audio"]), np.zeros(11200, dtype=np.int16)])
    speech = np.concatenate(pieces)
    if len(speech) < 160000:
        raise ValueError("Нужно минимум 10 с фоновой речи")
    blocks = speech[:len(speech) // 160000 * 160000].reshape(-1, 160000)
    embeddings = frontend.embed_clips(blocks, batch_size=128, ncpu=3)
    negatives = np.concatenate([embeddings[:, i:i + 16] for i in range(0, embeddings.shape[1] - 15, 3)])
    print("background", negatives.shape, flush=True)
    arrays = {}
    for group in ("negative_train", "positive_train"):
        samples = []
        for path in sorted((root / group).glob("*.wav")):
            wav = read_audio(path)
            active = np.flatnonzero(np.abs(wav.astype(float)) > 200)
            if not active.size:
                continue
            word = wav[max(0, active[0] - 320):active[-1] + 320][:24000]
            for k in range(3):
                start = rng.integers(len(speech) - 32000)
                scene = speech[start:start + 32000].astype(float)
                end = rng.integers(24800, 31000)
                if k == 0:
                    scene.fill(0)
                if k == 1:
                    scene[:end] = 0
                scene[end - len(word):end] = word * rng.uniform(0.25, 1.0)
                scene += rng.normal(0, rng.choice([0, 0, 5, 25]), 32000)
                samples.append(np.clip(scene, -32768, 32767).astype(np.int16))
        arrays[group] = frontend.embed_clips(np.stack(samples), batch_size=128, ncpu=3)
        print(group, arrays[group].shape, flush=True)
    arrays["negative_train"] = np.concatenate([arrays["negative_train"], negatives])
    return arrays


def features(root: Path, output: Path, background: Path | None) -> None:
    from openwakeword.utils import AudioFeatures

    frontend = AudioFeatures(inference_framework="onnx", ncpu=1)
    rng = np.random.default_rng(24)
    if background:
        np.savez(output, **contextual(frontend, root, background, rng))
        return
    arrays = {}
    for group in ("negative_train", "positive_train"):
        x = clips(root, group, rng)
        arrays[group] = frontend.embed_clips(x, batch_size=128, ncpu=3)
        print(group, arrays[group].shape, flush=True)
    np.savez(output, **arrays)


def train(inputs: Path, output: Path) -> None:
    import torch
    from openwakeword.train import Model

    torch.manual_seed(24)
    torch.set_num_threads(3)
    with np.load(inputs) as data:
        neg, pos = (torch.from_numpy(data[key]) for key in ("negative_train", "positive_train"))
    if pos.shape[1:] != (16, 96) or neg.shape[1:] != (16, 96):
        raise ValueError("Неверная размерность признаков")
    model = Model(input_shape=(16, 96), model_type="dnn", layer_dim=128, n_blocks=1)
    steps = 800

    def batches():
        for _ in range(steps):
            x = torch.cat([a[torch.randint(len(a), (128,))] for a in (neg, pos)])
            yield x, torch.cat([torch.zeros(128), torch.ones(128)])

    model.train_model(batches(), max_steps=steps, warmup_steps=50, hold_steps=200,
                      val_steps=[], negative_weight_schedule=[2], lr=0.0005)
    model.eval()
    model.export_to_onnx(str(output), class_mapping="vasya")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("features", "train"))
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--background", type=Path, help="Обучающие отрицательные записи JSONL")
    args = parser.parse_args()
    np.random.seed(24)
    if args.stage == "features":
        features(args.source, args.output, args.background)
    else:
        train(args.source, args.output)


if __name__ == "__main__":
    main()
