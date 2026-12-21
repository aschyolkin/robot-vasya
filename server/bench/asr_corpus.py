"""Искусственные тестовые реплики. Нет пользовательских записей и сетевых обращений."""

import argparse
import ctypes as c
import json
from pathlib import Path
import subprocess
import tempfile
import wave

from server.bench.asr_bench import BPS

# Символ | обозначает паузу в одной команде. Негативные примеры размечены явно.
COMMANDS = (
    "Вася, который час?",
    "Вася, сколько времени?",
    "Вась, скажи дату.",
    "Вася, погода в Туле.",
    "Вася, будет ли дождь завтра?",
    "Вася, сделай потише.",
    "Сделай погромче, Вася.",
    "Вася, экран поярче.",
    "Вася, убавь яркость.",
    "Вася, громкость сорок.",
    "Вася, установи яркость | пятьдесят.",
    "Вася, как дела у сервера?",
    "Вася, расскажи про Docker.",
    "Вася, зачем нужен Linux?",
    "Вася, как установить Python?",
    "Вася, открой GitHub.",
    "Вася, что умеет Debian?",
    "Вася, посчитай до десяти.",
    "Вася, запиши число двадцать | пять.",
    "Вася, напомни через | пятнадцать минут.",
    "Вася, сколько будет девять плюс семь?",
    "Вася, как называется столица Италии?",
    "Скажи, какая завтра будет температура утром и вечером, Вася.",
    "Вася, повтори за мной | мама мыла раму | и смотрела в окно.",
    "Вася, что интересного можно посмотреть в Санкт-Петербурге летом?",
    "Вася, назови три самых больших города России.",
)
CALLS = ("Вася.", "Эй, Вася!", "Василий.", "Вась!")
NEGATIVE = ("", "Ваня.", "Валя, который час?", "Ася, привет.", "Зовут его Вася.",
            "Новости спорта на нашем канале.", "А теперь прогноз погоды.", "Сделай потише.")


class Synth:
    """Синхронный интерфейс libespeak-ng для отдельного процесса генератора."""

    def __init__(self) -> None:
        self.api = c.CDLL("libespeak-ng.so.1")
        self.rate = self.api.espeak_Initialize(2, 0, None, 0)  # AUDIO_OUTPUT_SYNCHRONOUS
        if self.rate <= 0 or self.api.espeak_SetVoiceByName(b"ru") != 0:
            raise RuntimeError("eSpeak NG requires a Russian voice")
        self.audio = bytearray()
        callback = c.CFUNCTYPE(c.c_int, c.c_void_p, c.c_int, c.c_void_p)
        self.callback = callback(self._collect)
        self.api.espeak_SetSynthCallback(self.callback)
        self.api.espeak_Synth.argtypes = [c.c_char_p, c.c_size_t, c.c_uint, c.c_int,
                                         c.c_uint, c.c_uint, c.c_void_p, c.c_void_p]

    def _collect(self, data, count, events) -> int:
        if data and count:
            self.audio.extend(c.string_at(data, 2 * count))
        return 0

    def render(self, text: str) -> bytes:
        if not text:
            return bytes(BPS * 3)
        self.audio.clear()
        for i, part in enumerate(text.split("|")):
            if i:
                self.audio.extend(bytes(self.rate))  # 500 мс дополнительной паузы.
            data = part.strip().encode("utf-8")
            if self.api.espeak_Synth(data, len(data) + 1, 0, 1, 0, 1, None, None):
                raise RuntimeError("eSpeak NG synthesis failed")
        if not self.audio:
            raise RuntimeError("Empty eSpeak NG output")
        return subprocess.run(["ffmpeg", "-v", "error", "-f", "s16le", "-ar", str(self.rate),
                               "-ac", "1", "-i", "pipe:0", "-ar", "16000", "-f", "s16le", "pipe:1"],
                              input=bytes(self.audio), capture_output=True, check=True).stdout


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("/tmp"))
    args = parser.parse_args()
    directory = Path(tempfile.mkdtemp(prefix="vasya-asr-", dir=args.out))
    manifest = directory / "manifest.jsonl"
    voice = Synth()
    try:
        with manifest.open("x", encoding="utf-8") as output:
            for index, phrase in enumerate(COMMANDS + CALLS + NEGATIVE, 1):
                name = f"{index:03d}.wav"
                pcm = voice.render(phrase)
                with wave.open(str(directory / name), "wb") as wav:
                    wav.setparams((1, 2, 16000, 0, "NONE", ""))
                    wav.writeframes(pcm)
                row = dict(wav=name, text=phrase.replace(" | ", " "), command=phrase in COMMANDS,
                           wake=phrase not in NEGATIVE, turns_ms=[[0, len(pcm) * 1000 // BPS]] if phrase else [])
                print(json.dumps(row, ensure_ascii=False), file=output)
    finally:
        voice.api.espeak_Terminate()
    print(manifest)


if __name__ == "__main__":
    main()
