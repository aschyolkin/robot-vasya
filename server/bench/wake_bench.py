"""Offline comparison of full-utterance ASR and a short-prefix ASR wake gate.

Requires the local ASR lab artifacts. Outputs only aggregated results.
"""
import argparse
import json
import os
import math
from pathlib import Path
import subprocess
import tempfile
import time
import wave

from server.services.vad import find_wake_word

ROOT = Path(__file__).resolve().parents[2]
LAB = ROOT / 'server/bench/.local-asr'


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--synthetic', type=Path, required=True, help='asr_corpus JSONL')
    parser.add_argument('--prefix-seconds', type=float, default=2.0)
    args = parser.parse_args()
    if not math.isfinite(args.prefix_seconds) or args.prefix_seconds < 1 / 16000:
        parser.error('prefix must be positive')
    with tempfile.TemporaryDirectory(prefix='wake-bench-') as temp:
        directory = Path(temp)
        rows = []
        for group, manifest in [('real', LAB / 'corpus/manifest.jsonl'), ('synthetic', args.synthetic)]:
            for line in manifest.read_text().splitlines():
                row = json.loads(line)
                source = Path(row.get('audio', row.get('wav')))
                if not source.is_absolute():
                    source = manifest.parent / source
                with wave.open(str(source), 'rb') as audio:
                    if audio.getparams()[:3] != (1, 2, 16000):
                        raise ValueError('expected mono PCM16 16 kHz')
                    pcm = audio.readframes(audio.getnframes())
                ident = f'{group}-{len(rows)}'
                wake = row.get('wake', False)
                if type(wake) is not bool:
                    raise ValueError('wake should be boolean')
                full = directory / f'{ident}.wav'
                prefix = directory / f'{ident}-prefix.wav'
                for path, data in ((full, pcm), (prefix, pcm[:int(args.prefix_seconds * 16000) * 2])):
                    with wave.open(str(path), 'wb') as audio:
                        audio.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
                        audio.writeframes(data)
                rows.append({'id': ident, 'audio': str(full), 'prefix': str(prefix),
                             'wake': wake, 'duration': len(pcm) / 32000, 'group': group})
        full_manifest = directory / 'full.jsonl'
        prefix_manifest = directory / 'prefix.jsonl'
        for path, key in ((full_manifest, 'audio'), (prefix_manifest, 'prefix')):
            path.write_text(''.join(json.dumps({'id': row['id'], 'audio': row[key]}) + '\n' for row in rows))

        def run(command: list[str], env=None):
            start = time.monotonic()
            result = subprocess.run(command, check=True, capture_output=True, text=True,
                                    env=env, timeout=600)
            records = [json.loads(line) for line in result.stdout.splitlines()]
            if [r['id'] for r in records] != [r['id'] for r in rows]:
                raise ValueError('ASR output does not match manifest')
            return records, time.monotonic() - start, result.stderr

        tiny, tiny_wall, stderr = run([str(LAB / 'tiny/run.sh'), str(prefix_manifest), '--threads', '1'])
        usage = json.loads(stderr.strip().splitlines()[-1])
        tiny_rss = usage['peak_rss_kib']
        tiny_cpu = usage['user_seconds'] + usage['system_seconds']
        env = {**os.environ, 'ASR_GIGA_NO_SPIN': '1'}
        stats = directory / 'process.txt'
        giga, giga_wall, _ = run([
            '/usr/bin/time', '-f', '%M %U %S', '-o', str(stats),
            str(LAB / 'giga/.venv/bin/python'), str(LAB / 'giga/adapter.py'), str(full_manifest),
        ], env=env)
        rss, user, system = stats.read_text().split()
        resources = dict(tiny_cpu_s=round(tiny_cpu, 3), tiny_rss_kib=tiny_rss,
                         giga_cpu_s=round(float(user) + float(system), 3), giga_rss_kib=int(rss))
        report = {}
        for group in ('real', 'synthetic'):
            items = [(r, t, g) for r, t, g in zip(rows, tiny, giga) if r['group'] == group]
            seconds = sum(r['duration'] for r, _, _ in items)
            positives = sum(r['wake'] for r, _, _ in items)
            gate = [bool(find_wake_word(t['text'])) for _, t, _ in items]
            baseline = [bool(find_wake_word(g['text'])) for _, _, g in items]
            report[group] = {'samples': len(items), 'positives': positives, 'audio_seconds': round(seconds, 3),
                'baseline_missed': sum(r['wake'] and not b for (r, _, _), b in zip(items, baseline)),
                'baseline_false': sum(not r['wake'] and b for (r, _, _), b in zip(items, baseline)),
                'gate_missed': sum(r['wake'] and not b for (r, _, _), b in zip(items, gate)),
                'gate_false': sum(not r['wake'] and b for (r, _, _), b in zip(items, gate)),
                'combined_missed': sum(r['wake'] and not (b and g) for (r, _, _), b, g in zip(items, gate, baseline)),
                'full_asr_seconds_per_hour': 3600,
                'gated_asr_seconds_per_hour': round(3600 * sum(r['duration'] for (r, _, _), b in zip(items, gate) if b) / seconds, 2),
                'gate_processing_seconds': round(sum(t['seconds'] for _, t, _ in items), 3),
                'baseline_processing_seconds': round(sum(g['seconds'] for _, _, g in items), 3)}
        print(json.dumps({
            'resources': resources,
            'prefix_seconds': args.prefix_seconds,
            'tiny_wall_seconds_including_startup': round(tiny_wall, 3),
            'giga_wall_seconds_including_startup': round(giga_wall, 3),
            'groups': report,
        }, indent=2))


if __name__ == '__main__':
    main()
