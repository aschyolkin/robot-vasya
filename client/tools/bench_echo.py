"""Локальный опыт с опорным сигналом. Только синтетика, без записи и устройств."""

import json
import math
import sys
import time
from array import array
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from face.adapter import FaceAdapter
from net.client import VasyaClient
from net.config import ClientConfig
from protocol_events import FaceEventDispatcher

RATE = 16000
FRAME = RATE * 60 // 1000


def resample(signal: list[int], rate: int) -> list[int]:
    """Линейная интерполяция для ограниченной по полосе тестовой волны."""
    out = []
    for i in range(len(signal) * RATE // rate):
        pos, frac = divmod(i * rate, RATE)
        nxt = min(pos + 1, len(signal) - 1)
        out.append(round((signal[pos] * (RATE - frac) + signal[nxt] * frac) / RATE))
    return out


def calibrate(reference: list[int], mic: list[int]) -> tuple[int, float]:
    """Подбор задержки с шагом 1 мс и усиления на участке без встречного голоса."""
    if not reference:
        return 0, 0.0
    start = RATE // 5
    window = mic[start:start + FRAME]
    best, lag, gain = 0.0, 0, 0.0
    for delay in range(0, start + 1, RATE // 1000):
        part = reference[start - delay:start - delay + len(window)]
        energy = math.sumprod(part, part)
        if not energy:
            continue
        cross = math.sumprod(part, window)
        score = cross ** 2 / energy
        if score > best:
            best, lag, gain = score, delay, cross / energy
    return lag, gain


def cancel(mic: list[int], aligned: list[int], gain: float) -> list[int]:
    if not aligned:
        return mic
    return [round(sample - gain * ref) for sample, ref in zip(mic, aligned, strict=True)]


def measure(delay_ms: int, gain: float, reflection: float) -> dict:
    count = 30 * FRAME
    def chirp(t: float) -> int:
        return round(8000 * math.sin(math.tau * (240 * t + 450 * t * t)))

    speaker = [chirp(i / 24000) for i in range(count * 3 // 2)]
    lag = delay_ms * RATE // 1000
    echo = [0] * lag + [chirp(i / RATE) for i in range(count - lag)]
    near = [round(2500 * math.sin(math.tau * 317 * i / RATE)) if i >= count // 2 else 0
            for i in range(count)]
    mic = [round(sample * gain + (echo[i - 320] * reflection if i >= 320 else 0)) + near[i]
           for i, sample in enumerate(echo)]
    started = time.process_time()
    reference = resample(speaker, 24000)
    delay, fitted = calibrate(reference, mic)
    aligned = ([0] * delay + reference)[:count]
    setup_ms = (time.process_time() - started) * 1000
    output = []
    late = 0
    started = time.process_time()
    for i in range(0, count, FRAME):
        before = time.perf_counter()
        output.extend(cancel(mic[i:i + FRAME], aligned[i:i + FRAME], fitted))
        late += time.perf_counter() - before > FRAME / RATE
    cpu_ms = (time.process_time() - started) * 1000
    mid = count // 2
    erle = 10 * math.log10(sum(x*x for x in mic[:mid]) / max(1, sum(x*x for x in output[:mid])))
    error = sum((x-y)**2 for x, y in zip(near[mid:], output[mid:]))
    snr = 10 * math.log10(sum(x*x for x in near[mid:]) / max(1, error))
    return dict(delay_ms=delay_ms, estimated_ms=delay * 1000 / RATE, gain=gain, reflection=reflection,
                echo_reduction_db=round(erle, 1), near_snr_db=round(snr, 1),
                setup_cpu_ms=round(setup_ms, 2), cpu_ms=round(cpu_ms, 2), late=late, frames=30)


def tail(adaptive: bool, loud_frames: int) -> int:
    cfg = ClientConfig("ws://localhost", "test", "test", "test", adaptive_echo_tail=adaptive)
    client = VasyaClient(cfg, FaceEventDispatcher(FaceAdapter()))
    client._start_echo_tail()
    # Моделируем 10 кадров по 60 мс до верхней границы, без ожидания по часам.
    for i in range(10):
        frame = array("h", [4000 if i < loud_frames else 0] * FRAME)
        if not client._block_echo(frame.tobytes()):
            return i * 60
    return 600


if __name__ == "__main__":
    for delay in (43, 96):
        for gain in (0.2, 0.6):
            for reflection in (0.0, 0.08):
                print(json.dumps(measure(delay, gain, reflection)))
    for n in (0, 2, 10):
        print(json.dumps(dict(loud_ms=n*60, fixed_ms=tail(False, n), adaptive_ms=tail(True, n))))
