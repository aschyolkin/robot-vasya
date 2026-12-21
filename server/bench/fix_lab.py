"""Подбор написаний, которые Silero произносит правильно (eugene-low). Пишет /out/fix/<n>.wav + list.tsv."""
import sys, wave
import torch
SR = 48000
V = [
 "О да, гениальная идея.",
 "О, да, гениальная идея.",
 "О! Да. Гениальная идея.",
 "О-о, да, гениальная идея.",
 "Оо, да, гениальная идея.",
 "О да, гени+альная идея.",
 "О да, гениа+льная идея.",
 "О да, ге+ни+альная идея.",
 "О да, гени-альная идея.",
 "О да, гениа́льная идея.",
 "SSML:<speak><prosody pitch=\"low\">О.</prosody><break time=\"150ms\"/><prosody pitch=\"low\">Да, гени+альная идея.</prosody></speak>",
]
m = torch.package.PackageImporter("/models/v5_6_ru.pt").load_pickle("tts_models", "model")
torch.set_num_threads(4)
with open("/out/fix/list.tsv", "w", encoding="utf-8") as lst:
    for i, t in enumerate(V, 1):
        ssml = t[5:] if t.startswith("SSML:") else f'<speak><prosody pitch="low">{t}</prosody></speak>'
        a = m.apply_tts(ssml_text=ssml, speaker="eugene", sample_rate=SR)
        with wave.open(f"/out/fix/{i:02d}.wav", "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
            w.writeframes((a.clamp(-1, 1) * 32767).to(torch.int16).numpy().tobytes())
        lst.write(f"{i:02d}\t{t}\n")
