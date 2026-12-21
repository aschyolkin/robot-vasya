"""Сравнение порогов VAD по разметке, контрольным WAV Silero или модели пауз."""

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import wave

from server.bench.asr_bench import BPS, CHUNK, load_corpus, percentile, ratio
from server.services.vad import SAMPLE_RATE, build_vad_factory

# Отрезки голоса и вручную объединённые реплики в миллисекундах.
EXAMPLES = [
    ([(0, 600), (1020, 1600)], [(0, 1600)]),     # Число с паузой 420 мс.
    ([(0, 900), (1480, 2500)], [(0, 2500)]),     # Диктовка.
    ([(0, 520), (840, 1220)], [(0, 1220)]),      # Небольшая пауза в команде.
    ([(0, 800), (1440, 2020)], [(0, 800), (1440, 2020)]),  # Два разных вопроса.
    ([(0, 360)], [(0, 360)]),                    # Только имя.
]


@dataclass(frozen=True)
class Detection:
    """Время в мс. Начало и конец звука отделены от момента выдачи детектором."""

    start: float
    end: float
    emitted: int


def simulated_ends(voice: list, threshold: int) -> list[Detection]:
    ends = []
    first = 0
    for i, (_, end) in enumerate(voice):
        if i + 1 == len(voice) or voice[i + 1][0] >= end + threshold:
            ends.append(Detection(voice[first][0], end, end + threshold))
            first = i + 1
    return ends


def evaluate(cases: list) -> dict:
    delays = []
    cuts = merges = total = missed = false_alarms = boundaries = 0
    for segments, turns in cases:
        boundaries += max(0, len(turns) - 1)
        false_alarms += sum(not any(s.start < end and start < s.end for start, end in turns)
                            for s in segments)
        for i, (start, end) in enumerate(turns):
            total += 1
            hits = [s for s in segments if s.start < end and start < s.end]
            if not hits:
                missed += 1
                continue
            # Разрыв либо потеря хвоста длиннее одного кадра, включая короткое
            # продолжение, которое уже не набрало min_speech_duration.
            cut = len(hits) > 1 or hits[-1].end < end - CHUNK * 1000 / BPS
            cuts += cut
            merged = i + 1 < len(turns) and hits[-1].end > turns[i + 1][0]
            merges += merged
            if not cut and not merged and hits[0].start >= (turns[i - 1][1] if i else 0):
                delays.append(hits[0].emitted - end)
    return {"turns": total, "cuts": cuts, "merges": merges, "cut_rate": ratio(cuts, total),
            "merged_rate": ratio(merges, total), "boundaries": boundaries,
            "merged_boundary_rate": ratio(merges, boundaries), "missing": missed, "false_alarms": false_alarms,
            "timed": len(delays), "p50_ms": percentile(delays, .5), "p95_ms": percentile(delays, .95)}


def run_vad(model: Path, rows: list, threshold: int) -> list:
    vad = build_vad_factory(str(model), silence_ms=threshold)()
    cases = []
    for row in rows:
        vad.reset()
        segments = []
        pcm = row["pcm"] + bytes(BPS)
        pcm += bytes(-len(pcm) % CHUNK)
        for i in range(0, len(pcm), CHUNK):
            for segment in vad.accept(pcm[i:i + CHUNK]):
                start = segment.start_sample * 1000 / SAMPLE_RATE
                end = start + (len(segment) - segment.pre_roll_bytes) * 1000 / BPS
                segments.append(Detection(start, end, (i + CHUNK) * 1000 // BPS))
        cases.append((segments, row["turns_ms"]))
    return cases


def silero_controls(directory: Path) -> list[dict]:
    """Контроль Silero eugene из этапа 24 в порядке asr_corpus, нумерация с нуля."""
    import numpy as np

    rows = []
    gaps = {10: (1550, 1680, "command"), 18: (1690, 1860, "number"),
            19: (1340, 1480, "number"), 23: (2130, 2270, "dictation")}
    for index in range(38):
        with wave.open(str(directory / f"silero{index}.wav")) as wav:
            if wav.getparams()[:3] != (1, 2, SAMPLE_RATE):
                raise ValueError("Expected mono PCM16 16 kHz")
            pcm = wav.readframes(wav.getnframes())
        # Независимая от Silero VAD оценка границ речи на чистом синтезе.
        blocks = np.frombuffer(pcm[:len(pcm) // 320 * 320], "<i2").astype(float).reshape(-1, 160)
        active = np.flatnonzero(np.mean(blocks ** 2, axis=1) >= 100 ** 2)
        if bool(active.size) != (index != 30):
            raise ValueError(f"Unexpected speech in control set at index {index}")
        if index in gaps:
            left, right, _ = gaps[index]
            if (left // 10 - 1 not in active or right // 10 not in active
                    or np.any((active >= left // 10) & (active < right // 10))):
                raise ValueError(f"Expected Silero control pause at index {index}")
        turns = [(int(active[0]) * 10, int(active[-1] + 1) * 10)] if active.size else []
        rows.append(dict(group="original", pcm=pcm, turns_ms=turns))

    # Паузы между словами в этих четырёх WAV, измеренные по RMS в окнах 10 мс.
    for index, (left, right, group) in gaps.items():
        row = rows[index]
        start, end = row["turns_ms"][0]
        for gap in (350, 450, 550, 650, 750):
            extra = gap - (right - left)
            pos = (left + right) // 2 * BPS // 1000
            pcm = row["pcm"][:pos] + bytes(extra * BPS // 1000) + row["pcm"][pos:]
            rows.append(dict(group=group, pcm=pcm, turns_ms=[(start, end + extra)]))

    for first, second in ((0, 1), (3, 4), (11, 21)):
        a, b = rows[first], rows[second]
        start, end = a["turns_ms"][0]
        next_start, next_end = b["turns_ms"][0]
        for gap in (450, 550, 650, 750, 850, 950):
            pcm = (a["pcm"][:end * BPS // 1000] + bytes(gap * BPS // 1000)
                   + b["pcm"][next_start * BPS // 1000:])
            turns = [(start, end), (end + gap, end + gap + next_end - next_start)]
            rows.append(dict(group="pairs", pcm=pcm, turns_ms=turns))

    # Оригинальная синтетическая мелодия с затуханием каждой ноты, без вокала.
    t = np.arange(SAMPLE_RATE // 4) / SAMPLE_RATE
    notes = [np.sin(2 * np.pi * f * t) * np.sin(4 * np.pi * t) for f in (330, 392, 523, 494, 440, 392)]
    music = np.concatenate(notes * 4) * 900
    rows.append(dict(group="music_only", pcm=music.astype("<i2").tobytes(), turns_ms=[]))
    for row in rows[:26]:
        speech = np.frombuffer(row["pcm"], "<i2")
        mixed = np.clip(speech + music[:len(speech)], -32768, 32767)
        rows.append(dict(group="music", pcm=mixed.astype("<i2").tobytes(), turns_ms=row["turns_ms"]))
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vad-model", type=Path)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--manifest", type=Path)
    source.add_argument("--silero-dir", type=Path)
    args = parser.parse_args()
    if bool(args.vad_model) != bool(args.manifest or args.silero_dir):
        parser.error("--vad-model requires either --manifest or --silero-dir and vice versa")
    rows = silero_controls(args.silero_dir) if args.silero_dir else (
        load_corpus(args.manifest) if args.manifest else [])
    report = {"synthetic": bool(args.silero_dir) or not rows, "frame_ms": CHUNK * 1000 // BPS if rows else None}
    for threshold in (700, 500, 400):
        cases = (run_vad(args.vad_model, rows, threshold) if rows else
                 [(simulated_ends(voice, threshold), turns) for voice, turns in EXAMPLES])
        report[threshold] = evaluate(cases)
        if args.silero_dir:
            report[threshold]["groups"] = {
                name: evaluate([case for row, case in zip(rows, cases) if row["group"] == name])
                for name in sorted({row["group"] for row in rows})
            }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
