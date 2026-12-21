"""Добавляет тишину, слабый шум и соседние слова в набор microWakeWord."""
import argparse
import json
from pathlib import Path
import random

import numpy as np
from scipy.io import wavfile


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--background", type=Path, help="Отдельный JSONL без обращений")
    background = parser.parse_args().background
    root = Path("training/output/ru_vasya")
    target = ("speech" if background else "mix") / root
    rng = random.Random(24)
    noise = np.random.default_rng(24)
    negatives = sorted((root / "negative_train").glob("*.wav"))
    if not negatives:
        raise ValueError("Сначала выполните generate в каталоге тренера")
    # Разные классы получают одинаковые условия, тестовые слова не подмешиваем.
    for group in ("positive_train", "negative_train", "positive_test", "negative_test"):
        dest = target / group
        dest.mkdir(parents=True, exist_ok=False)
        for i, path in enumerate(sorted((root / group).glob("*.wav"))):
            sr, samples = wavfile.read(path)
            if sr != 16000:
                raise ValueError("Ожидается 16 кГц")
            active = np.flatnonzero(np.abs(samples.astype(float)) > 200)
            if not active.size:
                continue
            word = samples[max(0, active[0] - 640):active[-1] + 640]
            if len(word) > 24000:
                word = word[:24000]
            start = rng.randint(0, 24000 - len(word))
            bed = noise.normal(0, rng.choice([0, 0, 4, 25, 90]), 24000)
            bed[start:start + len(word)] += word
            if group.endswith("_train") and rng.random() < 0.6:
                _, speech = wavfile.read(rng.choice(negatives))
                end = start + len(word)
                size = min(len(speech), 24000 - end)
                bed[end:end + size] += speech[:size]
            wavfile.write(dest / f"{i}.wav", sr, np.clip(bed, -32768, 32767).astype(np.int16))
    for i in range(50):
        bed = noise.normal(0, rng.choice([0, 2, 10, 80, 250]), 24000)
        wavfile.write(target / "negative_train" / f"noise{i}.wav", 16000, bed.astype(np.int16))
    if background:
        words = sorted((root / "positive_train").glob("*.wav"))
        for i, line in enumerate(background.read_text(encoding="utf-8").splitlines()):
            row = json.loads(line)
            if row["wake"] is not False:
                raise ValueError("В фоне должно отсутствовать обращение")
            sr, pcm = wavfile.read(background.parent / row["audio"])
            if sr != 16000 or pcm.ndim != 1 or pcm.dtype != np.int16:
                raise ValueError("Ожидается PCM16 mono 16 кГц")
            pos = rng.randint(0, max(0, len(pcm) - 24000))
            scene = np.zeros(24000)
            scene[:min(len(pcm), 24000)] = pcm[pos:pos + 24000]
            name = f"scene{i}.wav"
            wavfile.write(target / "negative_train" / name, sr, scene.astype(np.int16))
            # Имя перед произвольной фразой. Не используем контрольные записи.
            _, word = wavfile.read(rng.choice(words))
            active = np.flatnonzero(np.abs(word.astype(float)) > 200)
            if not active.size:
                continue
            word = word[max(0, active[0] - 320):active[-1] + 320][:24000]
            start = rng.randint(0, 24000 - len(word))
            scene[start:start + len(word)] = word * rng.uniform(0.35, 1.0)
            wavfile.write(target / "positive_train" / name, sr, scene.astype(np.int16))


if __name__ == "__main__":
    main()
