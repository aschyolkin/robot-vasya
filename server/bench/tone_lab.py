"""База для сетки тональностей: eugene с SSML pitch low и x-low (vasya-bench:silero). /out/tone/base-<pitch>/<id>.wav"""
import wave
from pathlib import Path
import torch
SR = 48000
m = torch.package.PackageImporter("/models/v5_6_ru.pt").load_pickle("tts_models", "model")
torch.set_num_threads(4)
for line in Path("/w/tone_phrases.txt").read_text(encoding="utf-8").splitlines():
    if not line.strip() or line.startswith("#"):
        continue
    pid, text = line.split("\t", 1)
    for pitch in ("low", "x-low"):
        a = m.apply_tts(ssml_text=f'<speak><prosody pitch="{pitch}">{text}</prosody></speak>', speaker="eugene", sample_rate=SR)
        d = Path(f"/out/tone/base-{pitch}"); d.mkdir(parents=True, exist_ok=True)
        with wave.open(str(d / f"{pid}.wav"), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
            w.writeframes((a.clamp(-1, 1) * 32767).to(torch.int16).numpy().tobytes())
