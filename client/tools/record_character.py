"""Запись локальной сцены E через обычный FaceRunner. Без сети, микрофона и дисплея."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ["SDL_VIDEODRIVER"] = "dummy"
os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "client/src"))

import pygame as pg
from core.states import AssistantState as State
from face.adapter import EMOTIONS, FaceAdapter
from face.motion import SHAPES
from face.runner import FaceRunner
from net.audio import pcm_articulation
from protocol_events import FaceEventDispatcher
from statusbar import StatusModel

from protocol import Direction, Event, Llm, Stt, Tts, TtsState
from protocol.opus import OpusDecoder, OpusEncoder

FPS = 30
RATE = 24000
STEP = 60
SIZE = (1280, 720)
START = 120
LENGTH = 12 * FPS
SOURCE = ROOT / "server/bench/out/lab2/low-drawl-gruff/s1.wav"


def voice() -> list[bytes]:
    """Тот же звук после Opus используется в ролике и для анализа движения губ."""
    pcm = subprocess.check_output(
        ["ffmpeg", "-v", "error", "-i", str(SOURCE), "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"]
    )
    step = RATE * STEP * 2 // 1000
    encoder, decoder = OpusEncoder(RATE, STEP), OpusDecoder(RATE)
    try:
        return [
            decoder.decode(encoder.encode(pcm[i : i + step].ljust(step, b"\0")))
            for i in range(0, len(pcm), step)
        ]
    finally:
        encoder.close()
        decoder.close()


def gallery(path: Path) -> None:
    now = 0.0
    face = FaceAdapter(clock=lambda: now, animation_enabled=True, visemes_enabled=True)
    runner = FaceRunner(face, character=True, status=StatusModel())
    screen = pg.Surface(SIZE)
    for names, cols, rows, file in [(EMOTIONS, 4, 5, "emotions"), (tuple(SHAPES), 3, 3, "speech")]:
        sheet = pg.Surface((cols * 400, rows * 225))
        for index, name in enumerate(names):
            if file == "speech":
                face.set_state(State.SPEAKING)
                face.set_emotion("neutral")
                face.set_articulation(1, name)
            else:
                face.set_emotion(name)
            runner.draw_frame(screen, face.snapshot(), now, 1 / FPS)
            now += 0.65
            runner.draw_frame(screen, face.snapshot(), now, 1 / FPS)
            sheet.blit(
                pg.transform.smoothscale(screen, (400, 225)), (index % cols * 400, index // cols * 225)
            )
            now += 2.35
        pg.image.save(sheet, path / f"{file}.png")
    face.set_state(State.THINKING)
    face.set_caption(
        "Если подключить к интернету ещё и тостер, придётся научить его отличать завтрак от обновления прошивки."
    )
    runner.draw_frame(screen, face.snapshot(), now, 1 / FPS)
    for level in (100, 40):
        face.set_brightness(level)
        screen = pg.Surface((1920, 1080))
        runner.draw_frame(screen, face.snapshot(), now + 0.75, 1 / FPS)
        pg.image.save(screen, path / f"status-{level}.png")


def record(path: Path) -> None:
    frames = voice()
    now = 0.0
    face = FaceAdapter(clock=lambda: now, animation_enabled=True, visemes_enabled=True)
    runner = FaceRunner(face, character=True)
    events = FaceEventDispatcher(face, initial=State.IDLE)
    screen = pg.Surface(SIZE)
    sheet = pg.Surface((3 * 512, 288))

    def send(message):
        events.on_message(message, Direction.SERVER_TO_CLIENT)

    with tempfile.TemporaryDirectory() as tmp:
        track = Path(tmp) / "track.pcm"
        data = bytes(START * RATE * 2 // FPS) + b"".join(frames)
        track.write_bytes(data.ljust(LENGTH * RATE * 2 // FPS, b"\0"))
        command = [
            "ffmpeg",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "rawvideo",
            "-pixel_format",
            "rgb24",
            "-video_size",
            "1280x720",
            "-framerate",
            str(FPS),
            "-i",
            "pipe:0",
            "-f",
            "s16le",
            "-ar",
            str(RATE),
            "-ac",
            "1",
            "-i",
            str(track),
            "-c:v",
            "libx264",
            "-threads",
            "4",
            "-crf",
            "17",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "96k",
            "-movflags",
            "+faststart",
            str(path / "vasya-e.mp4"),
        ]
        with subprocess.Popen(command, stdin=subprocess.PIPE) as video:
            for i in range(LENGTH):
                now = i / FPS
                if i == 23:
                    events.on_event(Event.LISTEN_START)
                if i == 71:
                    events.on_event(Event.LISTEN_STOP)
                    send(Stt("demo", "Вася, подключим холодильник к интернету?"))
                if i == START:
                    send(Llm("demo", "sarcastic"))
                    send(Tts("demo", TtsState.START))
                    send(
                        Tts(
                            "demo",
                            TtsState.SENTENCE_START,
                            "О да. Гениальная идея.",
                            {"id": 1, "emotion": "smug", "gesture": "nod", "intensity": 1},
                        )
                    )
                if i == START + 64:
                    send(
                        Tts(
                            "demo",
                            TtsState.SENTENCE_START,
                            "Давай ещё тостер к интернету подключим, чего мелочиться.",
                            {"id": 2, "emotion": "sarcastic", "gesture": "shrug", "intensity": 1},
                        )
                    )
                index = (i - START) * 1000 // (FPS * STEP)
                if 0 <= index < len(frames):
                    face.set_articulation(*pcm_articulation(frames[index]))
                if i == 270:
                    send(Tts("demo", TtsState.STOP))
                if i == 289:
                    face.set_emotion("laugh")
                if i == 327:
                    face.set_emotion("neutral")
                runner.draw_frame(screen, face.snapshot(), now, 1 / FPS)
                if i in (16, 48, 283):
                    sheet.blit(
                        pg.transform.smoothscale(screen, (512, 288)), ((16, 48, 283).index(i) * 512, 0)
                    )
                if i == 204:
                    pg.image.save(screen, path / "preview.png")
                video.stdin.write(pg.image.tostring(screen, "RGB"))
        if video.returncode:
            raise subprocess.CalledProcessError(video.returncode, command)
    pg.image.save(sheet, path / "poses.png")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--gallery-only", action="store_true")
    args = parser.parse_args()
    pg.display.init()
    pg.font.init()
    pg.display.set_mode((1, 1))
    args.output.mkdir(parents=True, exist_ok=True)
    gallery(args.output)
    if not args.gallery_only:
        record(args.output)


if __name__ == "__main__":
    main()
