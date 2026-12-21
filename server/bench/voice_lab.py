"""Поиск «своего» голоса Васи на Silero (запуск в контейнере vasya-bench:silero).

* v4_ru speaker=random: случайный тембр; seed фиксирует его, эмбеддинг сохраняется
  в /out/lab/voices/random-<seed>.pt — потом голос грузится через voice_path.
* v5_6_ru + SSML <prosody>: штатные голоса ниже/медленнее.
Пишет /out/lab/<вариант>/<id>.wav. Текст — уже нормализованный (server/services/text_norm.py).
"""

from __future__ import annotations

import argparse
import html
import wave
from pathlib import Path

import torch

SR = 48000


def write(path: Path, audio: torch.Tensor) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = (audio.clamp(-1, 1) * 32767).to(torch.int16).numpy().tobytes()
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes(pcm)


def load(path: str):
    return torch.package.PackageImporter(path).load_pickle("tts_models", "model")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--phrases", type=Path, required=True)
    p.add_argument("--models", type=Path, default=Path("/models"))
    p.add_argument("--out", type=Path, default=Path("/out/lab"))
    p.add_argument("--seeds", default="1,2,3,4,5,6,7,8,9,10")
    args = p.parse_args()
    torch.set_num_threads(4)
    phrases = [line.split("\t", 2) for line in args.phrases.read_text(encoding="utf-8").splitlines()
               if line.strip() and not line.startswith("#")]

    v4 = load(str(args.models / "v4_ru.pt"))
    (args.out / "voices").mkdir(parents=True, exist_ok=True)
    for seed in (int(s) for s in args.seeds.split(",")):
        torch.manual_seed(seed)
        voice_file = args.out / "voices" / f"random-{seed}.pt"
        first = True
        for pid, _, text in phrases:
            if first:   # первая фраза задаёт случайный тембр, дальше — тот же сохранённый
                audio = v4.apply_tts(text=text, speaker="random", sample_rate=SR)
                v4.save_random_voice(str(voice_file))
                first = False
            else:
                audio = v4.apply_tts(text=text, speaker="random", sample_rate=SR, voice_path=str(voice_file))
            write(args.out / f"v4-random{seed:02d}" / f"{pid}.wav", audio)
        print("v4 random", seed, flush=True)

    v5 = load(str(args.models / "v5_6_ru.pt"))
    variants = {"low": '<prosody pitch="low">{}</prosody>',
                "xlow-slow": '<prosody pitch="x-low" rate="slow">{}</prosody>'}
    for speaker in ("aidar", "eugene", "xenia"):
        for pid, _, text in phrases:
            write(args.out / f"v5-{speaker}" / f"{pid}.wav",
                  v5.apply_tts(text=text, speaker=speaker, sample_rate=SR))
            for name, tpl in variants.items():
                ssml = f"<speak>{tpl.format(html.escape(text))}</speak>"
                write(args.out / f"v5-{speaker}-{name}" / f"{pid}.wav",
                      v5.apply_tts(ssml_text=ssml, speaker=speaker, sample_rate=SR))
        print("v5", speaker, flush=True)


if __name__ == "__main__":
    main()
