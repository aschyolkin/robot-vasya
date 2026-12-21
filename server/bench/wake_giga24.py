"""Проверить обращение в итоговых текстах GigaAM на размеченных WAV этапа 24."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from server.services.vad import find_wake_word

GIGA = Path(__file__).resolve().parent / ".local-asr/giga"


def evaluate(manifests: list[Path]) -> None:
    labels = []
    count = 0
    with tempfile.TemporaryDirectory(prefix="vasya-wake-") as tmp:
        data = Path(tmp) / "input.jsonl"
        with data.open("w", encoding="utf-8") as out:
            for manifest in manifests:
                group = []
                for line in manifest.read_text(encoding="utf-8").splitlines():
                    row = json.loads(line)
                    if type(row["wake"]) is not bool:
                        raise ValueError("Нужна явная метка wake=true/false")
                    path = manifest.parent / (row.get("wav") or row["audio"])
                    print(json.dumps({"id": count, "audio": str(path)}), file=out)
                    count += 1
                    group.append(row["wake"])
                if not group:
                    raise ValueError(f"Нет примеров в {manifest}")
                labels.append(group)
        result = subprocess.run(
            [GIGA / ".venv/bin/python", GIGA / "adapter.py", data],
            env={**os.environ, "ASR_GIGA_NO_SPIN": "1"},
            check=True, capture_output=True, text=True, timeout=600,
        )
        records = list(map(json.loads, result.stdout.splitlines()))
        if [r["id"] for r in records] != list(range(count)):
            raise ValueError("Ответы ASR не совпадают с запросами")
    stream = iter(records)
    for manifest, group in zip(manifests, labels):
        hits = [find_wake_word(next(stream)["text"]) for _ in group]
        print(json.dumps(dict(manifest=manifest.name, samples=len(group), positives=sum(group),
                              missed_indices=[i for i, wake in enumerate(group) if wake and not hits[i]],
                              false_indices=[i for i, wake in enumerate(group) if not wake and hits[i]])))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path, nargs="+")
    evaluate(parser.parse_args().manifest)
