"""Второй круг подбора голоса: Silero v5 eugene, сарказм через SSML (запуск в vasya-bench:silero).

Пишет /out/lab2/raw-<стиль>/<id>.wav (48 кГц) и low-<стиль>/ — то же на базе eugene-low.
(intensity у v5_6_ru на звук не влияет — проверено, файлы идентичны.)
Тон и обработку накладывает voice_fx2.sh на ПК.
"""

from __future__ import annotations

import argparse
import re
import wave
from pathlib import Path

import torch

SR = 48000


def write(path: Path, audio: torch.Tensor) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = (audio.clamp(-1, 1) * 32767).to(torch.int16).numpy().tobytes()
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes(pcm)


LOWER = {"x-high": "high", "high": "medium", "medium": "low", "low": "x-low", "x-low": "x-low"}


def lower_ssml(text: str) -> str:
    """База eugene-low: весь текст на ступень ниже, акценты разметки сохраняются (тоже на ступень ниже)."""
    if not text.startswith("<speak>"):
        return f'<speak><prosody pitch="low">{text}</prosody></speak>'
    body = text.removeprefix("<speak>").removesuffix("</speak>")
    out = []
    for part in re.split(r"(<prosody[^>]*>.*?</prosody>|<break[^>]*/>)", body):
        if part.startswith("<prosody"):
            m = re.search(r'pitch="([^"]+)"', part)
            part = (part.replace(m.group(0), f'pitch="{LOWER[m.group(1)]}"') if m
                    else part.replace("<prosody", '<prosody pitch="low"', 1))
        elif part.strip() and not part.startswith("<break"):
            part = f'<prosody pitch="low">{part}</prosody>'
        out.append(part)
    return "<speak>" + "".join(out) + "</speak>"


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--tsv", type=Path, required=True)
    p.add_argument("--models", type=Path, default=Path("/models"))
    p.add_argument("--out", type=Path, default=Path("/out/lab2"))
    p.add_argument("--speaker", default="eugene")
    args = p.parse_args()
    torch.set_num_threads(4)
    model = torch.package.PackageImporter(str(args.models / "v5_6_ru.pt")).load_pickle("tts_models", "model")
    for line in args.tsv.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        pid, style, text = line.split("\t", 2)
        kw = {"ssml_text": text} if text.startswith("<speak>") else {"text": text}
        write(args.out / f"raw-{style}" / f"{pid}.wav",
              model.apply_tts(speaker=args.speaker, sample_rate=SR, **kw))
        write(args.out / f"low-{style}" / f"{pid}.wav",
              model.apply_tts(speaker=args.speaker, sample_rate=SR, ssml_text=lower_ssml(text)))
        print(pid, style, flush=True)


if __name__ == "__main__":
    main()
