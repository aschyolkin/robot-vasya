"""GigaEdge VITS tts.oss.1.0.0, CPU. Окна и входы графов сверены с bench/gigaedge_voice24.py."""

from __future__ import annotations

import json
import re
from threading import Event
from typing import TYPE_CHECKING, Iterator

import numpy as np

from .gigaedge_text import Stresser, phrases

if TYPE_CHECKING:
    from .app import SegmentIn, VoiceConfig


class GigaEdgeEngine:
    sample_rate = 24000

    def __init__(self, cfg: VoiceConfig) -> None:
        import onnxruntime as ort

        root = cfg.gigaedge_model
        models = root / "models"
        ru = root / "text/ru"
        self.config = json.loads((models / "voice.json").read_text())
        if self.config["model_sample_rate"] != self.sample_rate or self.config["n_speakers"] != 2:
            raise ValueError("Ожидается GigaEdge TTS с двумя голосами, 24000 Гц")
        self.speaker = np.array([{"voice_1": 0, "voice_2": 1}[cfg.gigaedge_voice]], np.int64)
        self.vocab = {s: i for i, s in enumerate((models / "bert_vocab.txt").read_text().splitlines())}
        self.characters = {c: i for i, c in enumerate(self.config["supported_characters"])}
        options = ort.SessionOptions()
        options.intra_op_num_threads = cfg.threads
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC

        def load(path):
            return ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])

        self.stresser = Stresser(ru, load(ru / "stress.onnx"))
        if cfg.ruaccent:
            self.stresser.load_ruaccent(cfg.ruaccent_model)
        self.nets = {name: load(models / f"{name}.onnx") for name in
                     ("bert", "text_qf0", "full_text", "length_regulator", "flow", "decoder")}

    def _tokens(self, text: str) -> tuple[np.ndarray, dict[int, int]]:
        ids, positions = [], {}
        for match in re.finditer(r"\w+|[^\w\s]", text):
            start, stop = match.span()
            while start < stop:
                prefix = "" if start == match.start() else "##"
                for end in range(stop, start, -1):
                    key = prefix + text[start:end]
                    if key in self.vocab:
                        break
                else:
                    key, end = "[UNK]", stop
                positions.update(dict.fromkeys(range(start, end), len(ids)))
                ids.append(self.vocab[key])
                start = end
        return np.array([ids], np.int64), positions

    def _render(self, marked: str, pitch: int, speed: float, stop: Event) -> Iterator[bytes]:
        tokens, positions = self._tokens(marked.lower())
        mask = np.ones_like(tokens)
        bert, = self.nets["bert"].run(None, dict(token_ids=tokens, attention_mask=mask))
        symbols = np.zeros((1, 2 * len(marked) + 1), np.int64)
        symbols[0, 1::2] = [self.characters[ch] for ch in marked]
        inputs = dict(text_mask=np.ones_like(symbols), bert_emb=bert, bert_mask=mask, speaker_ids=self.speaker)
        emb, logits = self.nets["text_qf0"].run(None, dict(text_ids=symbols, **inputs))
        # Пять классов на признак. Класс 5 означает отсутствие признака у пробела или пунктуации.
        labels = np.full((*symbols.shape, 5), 5, np.int64)
        for i, ch in enumerate(marked):
            if ch.isalpha():
                row = logits[0, positions[i], :5].argmax(axis=0)
                row[0] = 2
                row[1] = min(4, max(0, int(row[1]) + pitch))
                labels[0, 2 * i + 1:2 * i + 3] = row
        m, logs, w, lengths = self.nets["full_text"].run(None, dict(
            **inputs, text_emb=emb, q_labels=labels, length_scale=np.full(symbols.shape, speed, np.float32),
            noise_scale_w=np.array([self.config["noise_scale_w"]], np.float32)))
        count = int(lengths.item())
        if not 0 < count <= 2000:
            raise ValueError("Неожиданная длительность фразы")
        if stop.is_set():
            return
        z, y = self.nets["length_regulator"].run(None, dict(
            m_p=m, logs_p=logs, w_ceil=w, attn_mask=np.ones((1, 1, count, symbols.size), np.int64),
            noise_scale=np.array([self.config["noise_scale"]], np.float32)))
        yield from self._decode(z, y, min(count, round(w.sum().item())), stop)

    def _decode(self, z: np.ndarray, y: np.ndarray, count: int, stop: Event) -> Iterator[bytes]:
        # Из 32 кадров окна декодера 13 переходят в следующее окно. Граф flow смотрит на 23 кадра вперёд.
        state = np.zeros((4, 4, 1, 192, 2), np.float32)
        prev = np.zeros((1, 13800), np.float32)
        x = np.zeros((1, 192, 32), np.float32)
        gain = 10 ** ((self.config["gain_db"] - 20) / 20)
        offset = 0
        for i in range(0, count, 19):
            if stop.is_set():
                return
            if offset < count:
                take = 32 if not offset else 19
                width = take + 23
                block = dict(prev_outputs=state, num_frames=np.array([width]), overlap=np.array([23]),
                             speaker_ids=self.speaker)
                for name, data in (("x", z), ("x_mask", y)):
                    source = data[:, :, offset:offset + width]
                    block[name] = np.pad(source, [(0, 0), (0, 0), (0, width - source.shape[-1])])
                out, state = self.nets["flow"].run(None, block)
                x[:, :, -take:] = out[:, :, :take]
                offset += take
            wav, prev = self.nets["decoder"].run(None, dict(x=x, prev_outputs=prev, speaker_ids=self.speaker,
                                                           num_frames=np.array([32]), overlap=np.array([13])))
            audio = wav.ravel()[:min(19, count - i) * (wav.size // 32)]
            yield (np.clip(audio * gain, -1, 1) * 32767).astype("<i2").tobytes()
            x[:, :, :13] = x[:, :, 19:]
            x[:, :, 13:] = 0

    def synthesize(self, text: str) -> bytes:
        from .app import SegmentIn
        return self.synthesize_segments([SegmentIn(text=text)], Event())

    def synthesize_segments(self, segments: list[SegmentIn], stop: Event) -> bytes:
        pcm = bytearray()
        spoken = False
        for segment in segments:
            if segment.break_ms:
                pcm.extend(bytes(2 * self.sample_rate * segment.break_ms // 1000))
                continue
            speed = {"fast": 0.85, "slow": 1.15, None: 1.0}[segment.rate]
            for phrase in phrases(segment.text):
                if stop.is_set():
                    return b""
                pitch = segment.pitch_step or int(phrase.endswith("?"))
                marked = self.stresser.mark(phrase)
                if stop.is_set():
                    return b""
                for audio in self._render(marked, pitch, speed, stop):
                    pcm.extend(audio)
                    spoken = True
                    if len(pcm) > 60 * self.sample_rate * 2:
                        raise ValueError("Длина аудио превышает лимит API")
        if len(pcm) > 60 * self.sample_rate * 2:
            raise ValueError("Длина аудио превышает лимит API")
        return bytes(pcm) if spoken and not stop.is_set() else b""
