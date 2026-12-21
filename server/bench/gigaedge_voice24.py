"""Проверка двух голосов GigaEdge VITS на заранее размеченных коротких фразах."""
import argparse
import json
import subprocess
import re
import wave

import numpy as np
import onnxruntime as ort

from server.bench.edge24 import GE

MODELS = GE / "weights/tts/model/models"
PHRASES = ["привЕт, я вАся.", "вАся, включИ свет.", "Ёжик, включИ свет."]


def prepare() -> dict:
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 1
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
    return {name: ort.InferenceSession(str(MODELS / (name + ".onnx")), opts, providers=["CPUExecutionProvider"])
            for name in ("bert", "text_qf0", "full_text", "length_regulator", "flow", "decoder")}


def synth(nets: dict, marked: str, voice: int) -> np.ndarray:
    """Ударная гласная заглавная. В этом наборе нет чисел и вопросов."""
    config = json.loads((MODELS / "voice.json").read_text())
    vocab = {s: i for i, s in enumerate((MODELS / "bert_vocab.txt").read_text().splitlines())}
    ids, positions = [], {}
    for match in re.finditer(r"\w+|[^\w\s]", marked.lower()):
        start, stop = match.span()
        while start < stop:
            prefix = "" if start == match.start() else "##"
            for end in range(stop, start, -1):
                key = prefix + marked[start:end].lower()
                if key in vocab:
                    positions.update(dict.fromkeys(range(start, end), len(ids)))
                    ids.append(vocab[key])
                    start = end
                    break
            else:
                raise ValueError(match.group())
    tokens = np.array([ids], np.int64)
    mask = np.ones_like(tokens)
    bert, = nets["bert"].run(None, dict(token_ids=tokens, attention_mask=mask))
    symbols = np.zeros((1, 2 * len(marked) + 1), np.int64)
    symbols[0, 1::2] = [config["supported_characters"].index(ch) for ch in marked]
    speaker = np.array([voice], np.int64)
    inputs = dict(text_mask=np.ones_like(symbols), bert_emb=bert, bert_mask=mask, speaker_ids=speaker)
    emb, logits = nets["text_qf0"].run(None, dict(text_ids=symbols, **inputs))
    labels = np.full((*symbols.shape, 5), 5, np.int64)
    for i, ch in enumerate(marked):
        if ch.isalpha():
            label = logits[0, positions[i], :5].argmax(axis=0)
            label[0] = 2
            labels[0, 2 * i + 1:2 * i + 3] = label
    m, logs, w, lengths = nets["full_text"].run(None, dict(
        **inputs, text_emb=emb, q_labels=labels, length_scale=np.ones_like(symbols, np.float32),
        noise_scale_w=np.array([config["noise_scale_w"]], np.float32)))
    count = int(lengths.item())
    if not 0 < count <= 1000:
        raise ValueError("Неожиданная длина фразы")
    z, y = nets["length_regulator"].run(None, dict(
        m_p=m, logs_p=logs, w_ceil=w, attn_mask=np.ones((1, 1, count, symbols.size), np.int64),
        noise_scale=np.array([config["noise_scale"]], np.float32)))
    # Окна SDK. На каждом шаге отдаём 19 готовых кадров из 32.
    state = np.zeros((4, 4, 1, 192, 2), np.float32)
    prev = np.zeros((1, 13800), np.float32)
    x = np.zeros((1, 192, 32), np.float32)
    offset, pieces = 0, []
    for i in range(0, min(round(w.sum().item()), count), 19):
        if offset < count:
            take = 32 if not offset else 19
            width = take + 23
            pad = max(0, offset + width - count)
            block = dict(prev_outputs=state, num_frames=np.array([width]), overlap=np.array([23]),
                         speaker_ids=speaker)
            for name, data in (("x", z), ("x_mask", y)):
                block[name] = np.pad(data[:, :, offset:offset + width], [(0, 0), (0, 0), (0, pad)])
            out, state = nets["flow"].run(None, block)
            x[:, :, -take:] = out[:, :, :take]
            offset += take
        wav, prev = nets["decoder"].run(None, dict(x=x, prev_outputs=prev, speaker_ids=speaker,
                                                  num_frames=np.array([32]), overlap=np.array([13])))
        pieces.append(wav.flatten()[:min(19, count - i) * (wav.size // 32)])
        x[:, :, :13] = x[:, :, 19:]
        x[:, :, 13:] = 0
    return np.clip(np.concatenate(pieces) * 10 ** ((config["gain_db"] - 20) / 20), -1, 1)

# Дополнительный контроль после выбора порогов. Порядок задан, классы чередуются.
PAIRS = [
    ("вАся.", "Ася."),
    ("вАся, включИ свет.", "вАня, включИ свет."),
    ("вАся, скажИ врЕмя.", "вАля, скажИ врЕмя."),
    ("повторИ, вАся.", "повторИ, мАша."),
    ("эй, вАся.", "эй, пАша."),
    ("вАсь, открОй окнО.", "вАнь, открОй окнО."),
    ("вАся, дОброе Утро.", "с дОбрым Утром."),
    ("прибАвь звук, вАся.", "прибАвь звук, кУзя."),
    ("слУшай, вАся.", "слУшай, алИса."),
    ("васИлий, привЕт.", "зовУт егО вАся."),
    ("вАся, остановИсь.", "вАша останОвка."),
    ("переключИ канАл, вАся.", "переключИ канАл, Ёжик."),
]


def controls(graphs: dict) -> None:
    directory = GE / "vits_control"
    directory.mkdir(exist_ok=False)
    with ((directory / "vits.jsonl").open("w") as out,
          (directory / "calls.jsonl").open("w") as calls,
          (directory / "other.jsonl").open("w") as other):
        for speaker in range(2):
            for index, pair in enumerate(PAIRS):
                for label, text in zip((True, False), pair):
                    path = directory / f"{speaker}-{index}-{int(label)}.wav"
                    pcm = synth(graphs, text, speaker)
                    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "s16le", "-ar", "24000",
                                    "-ac", "1", "-i", "-", "-ar", "16000", str(path)],
                                   input=(pcm * 32767).astype("<i2").tobytes(), check=True)
                    line = json.dumps(dict(audio=path.name, wake=label, text=text.lower()))
                    print(line, file=out)
                    print(line, file=calls if label else other)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--controls", action="store_true")
    graphs = prepare()
    if parser.parse_args().controls:
        controls(graphs)
        raise SystemExit(0)
    for speaker_id in range(2):
        for index, phrase in enumerate(PHRASES):
            pcm = synth(graphs, phrase, speaker_id)
            path = GE / f"voice_{speaker_id + 1}_{index}.wav"
            with wave.open(str(path), "wb") as output:
                output.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
                output.writeframes((pcm * 32767).astype("<i2").tobytes())
            print(path.name, round(len(pcm) / 24000, 3), float(np.max(np.abs(pcm))))
