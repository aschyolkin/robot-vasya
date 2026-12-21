"""Локальная проверка русских моделей microWakeWord для этапа 24."""
from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
import re
import subprocess
import wave

ROOT = Path(__file__).resolve().parent / ".local-asr"
CONTROL = ROOT / "oleg-models/control"
NAMES = {"kuzya": "Кузя", "alisa": "Алиса", "skynet": "Скайнет", "vasya": "Вася"}
PHRASES = (
    "{}!", "{}, включи свет", "{}, какая погода?", "{}, сколько времени?",
    "Привет, {}", "Сделай погромче, {}",
)


def write_manifest(name: str, rows: list[dict]) -> None:
    data = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    (CONTROL / f"{name}.jsonl").write_text(data, encoding="utf-8")
    print(name, len(rows), flush=True)


def read_pcm(raw: bytes) -> bytes:
    with wave.open(io.BytesIO(raw), "rb") as wav:
        if wav.getparams()[:3] != (1, 2, 16000):
            raise ValueError("Ожидается PCM16 mono 16 кГц")
        return wav.readframes(wav.getnframes())


def prepare_golos() -> None:
    import pyarrow.parquet as pq

    corpus = pq.read_table(ROOT / "corpus/golos-farfield-test.parquet")
    seen = set()
    mentions = []
    for name in ("golos40", "eval"):
        source = ROOT / f"mww/control/{name}.jsonl"
        rows = []
        for line in source.read_text(encoding="utf-8").splitlines():
            wav = source.parent / json.loads(line)["audio"]
            number = int(wav.stem.removeprefix("golos-"))
            if number in seen or number < 1:
                raise ValueError(f"Неверный или повторный номер {number}")
            seen.add(number)
            original = corpus["audio"][number - 1]["bytes"].as_py()
            if read_pcm(wav.read_bytes()) != read_pcm(original):
                raise ValueError(f"Не совпадает PCM для {wav.name}")
            text = (corpus["transcription"][number - 1].as_py() or "").casefold()
            tokens = re.findall(r"[а-яёa-z]+", text)
            if "алиса" in tokens:
                mentions.append({"audio": str(wav), "wake": True})
            if tokens and not re.search(r"алис|скай|куз|\bвас|alice|sky|kuz|vas", text):
                rows.append({"audio": str(wav), "wake": False})
        write_manifest(name, rows)
    write_manifest("alisa_mentions", mentions)


def prepare_piper() -> None:
    import numpy as np
    from scipy.io import wavfile
    from scipy.signal import resample_poly

    training = ROOT / "mww-training/training"
    piper = training / "piper_binary/piper/piper"
    samples = {name: [] for name in NAMES}
    for voice in ("denis", "dmitri", "irina", "ruslan"):
        model = training / f"piper_models/ru_RU-{voice}-medium.onnx"
        requests = []
        for name, word in NAMES.items():
            for i, template in enumerate(PHRASES):
                path = str(CONTROL / f"{name}-{voice}-{i}.wav")
                text = template.format(word)
                requests.append({"text": text, "output_file": path})
                samples[name].append({"audio": path, "wake": True, "text": text})
        data = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in requests)
        subprocess.run([piper, "-q", "-m", model, "--json-input", "--sentence_silence", "0"],
                       input=data.encode("utf-8"), check=True, stdout=subprocess.DEVNULL)
        for row in requests:
            path = row["output_file"]
            rate, pcm = wavfile.read(path)
            if rate != 22050 or pcm.dtype != np.int16 or pcm.ndim != 1 or not pcm.any():
                raise ValueError(f"Неожиданный формат или тишина в {path}")
            audio = resample_poly(pcm.astype(np.float64), 16000, rate)
            wavfile.write(path, 16000, np.clip(np.rint(audio), -32768, 32767).astype(np.int16))
    for name, rows in samples.items():
        write_manifest(name, rows)


def prepare_other_names() -> None:
    """Те же реплики с другими именами для проверки детекторов «Вася»."""
    rows = []
    for name in ("alisa", "skynet", "kuzya"):
        for line in (CONTROL / f"{name}.jsonl").read_text(encoding="utf-8").splitlines():
            rows.append({**json.loads(line), "wake": False})
    write_manifest("other_names", rows)


def run(name: str, window: int | None) -> None:
    from mww_eval import evaluate

    model = (ROOT / "mww/speech/ru_vasya_mww.tflite" if name == "vasya" else
             ROOT / f"oleg-models/{name}/{name}_mww.tflite")
    config = json.loads(model.with_suffix(".json").read_text(encoding="utf-8"))["micro"]
    cutoff = config["probability_cutoff"]
    if window is None:
        window = config["sliding_window_size"]
    manifests = [CONTROL / f"{key}.jsonl" for key in (name, "golos40", "eval")]
    if name == "alisa":
        manifests.append(CONTROL / "alisa_mentions.jsonl")
    if name == "vasya":
        manifests.append(ROOT / "mww/control/silero.jsonl")
    for manifest in manifests:
        result = evaluate(model, manifest, cutoff, window, "continuous")
        print(json.dumps(dict(model=name, dataset=manifest.stem, cutoff=cutoff,
                              window=window, **result)), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "other_names", "alisa", "skynet", "vasya"))
    parser.add_argument("--window", choices=(5, 10), type=int)
    args = parser.parse_args()
    if args.action in ("prepare", "other_names"):
        if args.window is not None:
            parser.error("--window применим только при оценке моделей")
        if args.action == "other_names":
            prepare_other_names()
            return
        if all((CONTROL / f"{name}.jsonl").is_file() for name in NAMES):
            parser.error(f"Для повторного прогона используйте готовый набор {CONTROL}")
        CONTROL.mkdir(exist_ok=True)
        prepare_golos()
        prepare_piper()
        prepare_other_names()
    else:
        run(args.action, args.window)


if __name__ == "__main__":
    main()
