"""Бенчмарк русских голосов TTS (ТЗ server/03): RHVoice, Piper, Silero на одинаковых фразах.

Запускается в отдельном контейнере на каждый движок (server/bench/Dockerfile.<движок>), чтобы память
одного не мешала замерам другого:

    python tts_bench.py --engine piper --voices denis,irina --phrases tts_phrases.txt \
        --models /models --out /out

Пишет /out/<движок>-<голос>/<id>.wav (PCM 16 бит, моно, родная частота движка) и
/out/<движок>.json: загрузка, время синтеза каждой фразы, время до первого аудио, RTF, пик RSS.
Текст фраз передаётся как есть — без нормализации чисел (её отсутствие — часть сравнения).
"""

from __future__ import annotations

import argparse
import json
import logging
import resource
import subprocess
import tempfile
import time
import wave
from pathlib import Path
from typing import Iterator

log = logging.getLogger("tts_bench")
Chunk = tuple[bytes, int]          # PCM int16 моно, частота


def peak_rss_mb() -> float:
    own = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    child = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    return round(max(own, child) / 1024, 1)


# --- движки: load(voice) -> synth(text) -> итератор кусков PCM ---------------------------------

class RHVoice:
    """CLI RHVoice-test (Debian rhvoice 1.14). Голос грузится на каждую фразу — время включает загрузку."""

    name = "rhvoice"
    license = "RHVoice: LGPL-2.1+; голоса — см. /usr/share/doc/rhvoice-russian/copyright"

    def __init__(self, models: Path) -> None:
        pass

    def load(self, voice: str) -> None:
        self.voice = voice

    def synth(self, text: str) -> Iterator[Chunk]:
        with tempfile.NamedTemporaryFile(suffix=".wav") as tmp:
            subprocess.run(["RHVoice-test", "-p", self.voice, "-o", tmp.name],
                           input=text.encode(), check=True, timeout=120)
            with wave.open(tmp.name) as w:
                assert w.getsampwidth() == 2 and w.getnchannels() == 1
                yield w.readframes(w.getnframes()), w.getframerate()


class Piper:
    """piper-tts (piper1-gpl), голоса ru_RU-*-medium с Hugging Face rhasspy/piper-voices."""

    name = "piper"
    license = "piper1-gpl: GPL-3.0; голоса — MODEL_CARD каждой модели"

    def __init__(self, models: Path) -> None:
        self.models = models

    def load(self, voice: str) -> None:
        from piper import PiperVoice
        self.voice = PiperVoice.load(str(self.models / f"ru_RU-{voice}-medium.onnx"))

    def synth(self, text: str) -> Iterator[Chunk]:
        for chunk in self.voice.synthesize(text):     # по предложениям
            yield chunk.audio_int16_bytes, chunk.sample_rate


class Silero:
    """Silero TTS v5_6_ru (torch.package), CPU."""

    name = "silero"
    license = "Silero v5_6_ru: CC BY-NC-SA 4.0 (только некоммерческое; LICENSE silero-models)"
    sample_rate = 48000

    def __init__(self, models: Path) -> None:
        import torch
        torch.set_num_threads(4)
        self.torch = torch
        importer = torch.package.PackageImporter(str(models / "v5_6_ru.pt"))
        self.model = importer.load_pickle("tts_models", "model")
        self.model.to(torch.device("cpu"))

    def load(self, voice: str) -> None:
        self.voice = voice

    def synth(self, text: str) -> Iterator[Chunk]:
        with self.torch.inference_mode():
            audio = self.model.apply_tts(text=text, speaker=self.voice, sample_rate=self.sample_rate,
                                         put_accent=True, put_yo=True)
        pcm = (audio.clamp(-1, 1) * 32767).to(self.torch.int16).numpy().tobytes()
        yield pcm, self.sample_rate


ENGINES = {"rhvoice": RHVoice, "piper": Piper, "silero": Silero}


def read_phrases(path: Path) -> list[tuple[str, str, str]]:
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            pid, cat, text = line.split("\t", 2)
            out.append((pid, cat, text))
    return out


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--engine", choices=ENGINES, required=True)
    p.add_argument("--voices", required=True, help="через запятую")
    p.add_argument("--phrases", type=Path, required=True)
    p.add_argument("--models", type=Path, default=Path("/models"))
    p.add_argument("--out", type=Path, default=Path("/out"))
    p.add_argument("--label", help="имя в выводе (по умолчанию = движок), напр. silero_norm")
    args = p.parse_args()
    logging.basicConfig(level="INFO", format="%(asctime)s %(message)s")

    phrases = read_phrases(args.phrases)
    label = args.label or args.engine
    t0 = time.perf_counter()
    engine = ENGINES[args.engine](args.models)
    report = {"engine": args.engine, "license": engine.license,
              "init_s": round(time.perf_counter() - t0, 3), "voices": {}}
    for voice in args.voices.split(","):
        t0 = time.perf_counter()
        engine.load(voice)
        load_s = time.perf_counter() - t0
        vdir = args.out / f"{label}-{voice}"
        vdir.mkdir(parents=True, exist_ok=True)
        rows = []
        for pid, cat, text in phrases:
            t0 = time.perf_counter()
            first = None
            pcm, rate = bytearray(), 0
            try:
                for data, rate in engine.synth(text):
                    if first is None:
                        first = time.perf_counter() - t0
                    pcm += data
            except Exception as exc:          # движок не осилил фразу — фиксируем, идём дальше
                log.warning("%s/%s %s: %s", args.engine, voice, pid, exc)
                rows.append({"id": pid, "category": cat, "error": str(exc)[:200]})
                continue
            total = time.perf_counter() - t0
            audio_s = len(pcm) / 2 / rate
            with wave.open(str(vdir / f"{pid}.wav"), "wb") as w:
                w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(bytes(pcm))
            rows.append({"id": pid, "category": cat, "synth_s": round(total, 3),
                         "first_audio_s": round(first or total, 3), "audio_s": round(audio_s, 2),
                         "rtf": round(total / audio_s, 3) if audio_s else None, "sample_rate": rate})
            log.info("%s/%s %s: %.2f с на %.1f с аудио", args.engine, voice, pid, total, audio_s)
        report["voices"][voice] = {"load_s": round(load_s, 3), "phrases": rows}
    report["peak_rss_mb"] = peak_rss_mb()
    (args.out / f"{label}.json").write_text(json.dumps(report, ensure_ascii=False, indent=1),
                                                  encoding="utf-8")
    log.info("пик RSS %.0f МБ", report["peak_rss_mb"])


if __name__ == "__main__":
    main()
