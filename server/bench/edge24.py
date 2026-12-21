"""Локальные эксперименты с GigaEdge и Harvard multilingual_kws для этапа 24."""
from __future__ import annotations

import argparse
import ctypes as ct
import json
from pathlib import Path
import resource
import time
import wave

import numpy as np

LAB = Path(__file__).resolve().parent / ".local-asr"
GE = LAB / "gigaedge"
HK = LAB / "harvard"
COMMON = LAB / "oleg-models/control"
CONTROL = LAB / "mww/control"
TRAIN = LAB / "mww-training/pilot/training/output/ru_vasya"
TESTS = [CONTROL / "silero.jsonl", *(COMMON / f"{key}.jsonl" for key in
                                   ("vasya", "other_names", "golos40", "eval"))]


def audio(path: Path) -> np.ndarray:
    with wave.open(str(path)) as w:
        if w.getparams()[:3] != (1, 2, 16000):
            raise ValueError(path)
        return np.frombuffer(w.readframes(w.getnframes()), "<i2")


def read_set(path: Path):
    for line in path.read_text().splitlines():
        row = json.loads(line)
        if type(row["wake"]) is not bool:
            raise ValueError("Нужна метка обращения")
        yield audio(path.parent / (row.get("wav") or row["audio"])), row["wake"]


def features(pcm: np.ndarray, asr: bool = False) -> np.ndarray:
    func = ct.CDLL(str(GE / "features.so")).features
    floats = np.ctypeslib.ndpointer(np.float32, flags="C_CONTIGUOUS")
    func.argtypes = [floats, ct.c_int, floats, ct.c_int, ct.c_int]
    buf = np.empty(len(pcm) // 160 * 64, np.float32)
    size = func(np.ascontiguousarray(pcm, np.float32) / 32768, len(pcm), buf, buf.size, asr)
    if size < 0 or size % 64:
        raise ValueError("Неверный размер входных признаков")
    return buf[:size].reshape(-1, 64)


class Spotter:
    """Состояние сети переносится между блоками по 80 мс."""
    def __init__(self):
        from ai_edge_litert.interpreter import Interpreter

        self.net = Interpreter(model_path=str(GE / "weights/spotter/model/hotword.tflite"),
                               experimental_preserve_all_tensors=True, num_threads=1)
        self.net.allocate_tensors()
        self.inputs = self.net.get_input_details()
        self.outputs = self.net.get_output_details()
        for a, b in zip(self.inputs[1:], self.outputs[1:], strict=True):
            if a["name"].replace("state_in", "state_out") != b["name"]:
                raise ValueError("Несовместимые состояния")
            self.net.set_tensor(a["index"], np.zeros(a["shape"], np.float32))

    def extract(self, pcm: np.ndarray) -> tuple:
        stride = 1280 * 500
        if len(pcm) > stride + 160:
            parts = []
            for start in range(0, len(pcm) - 1439, stride):
                t, x, y = self.extract(pcm[start:start + stride + 160])
                parts.append((t + start, x, y))
            return tuple(np.concatenate(a) for a in zip(*parts))
        frames = features(pcm)
        embedding, predictions = [], []
        for block in frames[:len(frames) // 8 * 8].reshape(-1, 8, 64):
            self.net.set_tensor(self.inputs[0]["index"], block[None])
            self.net.invoke()
            predictions.append(self.net.get_tensor(self.outputs[0]["index"])[:, 0])
            embedding.append(self.net.get_tensor(2473))  # Перед двумя выходными слоями этой ревизии.
            for a, b in zip(self.inputs[1:], self.outputs[1:]):
                self.net.set_tensor(a["index"], self.net.get_tensor(b["index"]))
        times = (np.arange(len(embedding)) + 1).repeat(2) * 1280 + 160
        return times, np.concatenate(embedding), np.concatenate(predictions)


def stream(rows: list) -> tuple:
    pieces = [np.zeros(32000, np.int16)]
    silence = np.zeros(11200, np.int16)
    for pcm, _ in rows:
        pieces.extend([pcm, silence])
    return np.concatenate(pieces), np.r_[32000, 32000 + np.cumsum([len(p) + 11200 for p, _ in rows])]


def training(extractor) -> tuple:
    rng = np.random.default_rng(24)
    rows, ends = [], []
    for label in (True, False):
        for path in sorted((TRAIN / ("positive_train" if label else "negative_train")).glob("*.wav")):
            pcm = audio(path)
            active = np.flatnonzero(np.abs(pcm.astype(float)) > 200)
            segment = pcm[active[0]:active[-1] + 1][:20000]
            end = max(len(segment), rng.integers(12800, 22000))
            new = np.zeros(24000, np.int16)
            new[end - len(segment):end] = segment
            ends.append(end)
            rows.append((new, label))
    pcm, boundaries = stream(rows)
    times, x, _ = extractor().extract(pcm)
    distance = times - (boundaries[:-1] + ends)[np.clip(np.searchsorted(boundaries, times) - 1, 0, len(rows) - 1)]
    # У положительных фраз берём решения вскоре после конца слова.
    mask = (times > 32000) & (distance >= 0) & (distance < 6400)
    labels = np.array([label for _, label in rows])[np.searchsorted(boundaries, times[mask]) - 1]
    other = list(read_set(CONTROL / "train.jsonl"))
    if any(label for _, label in other):
        raise ValueError("Нужен отрицательный фон")
    print("training", x[mask].shape, flush=True)
    _, background, _ = extractor().extract(stream(other)[0])
    return np.vstack([x[mask], background[::3]]), np.r_[labels, np.zeros(len(background[::3]), bool)]


def learn(extractor, folder: Path) -> None:
    from sklearn.linear_model import LogisticRegression
    from sklearn.preprocessing import StandardScaler

    x, y = training(extractor)
    scaler = StandardScaler().fit(x)
    model = LogisticRegression(C=0.01, max_iter=1000, random_state=24).fit(scaler.transform(x), y)
    weights = model.coef_[0] / scaler.scale_
    np.savez(folder / "head.npz", weights=weights, bias=model.intercept_[0] - scaler.mean_ @ weights)
    print("fit", len(y), int(y.sum()), flush=True)


def evaluate(extractor, folder: Path, paths: list[Path]) -> None:
    with np.load(folder / "head.npz") as model:
        weights, bias = model["weights"], model["bias"]
    for path in paths:
        rows = list(read_set(path))
        pcm, boundaries = stream(rows)
        start = time.process_time()
        t, x, raw = extractor().extract(pcm)
        scores = 1 / (1 + np.exp(-np.clip(x @ weights + bias, -80, 80)))
        expected = np.array([label for _, label in rows])
        for kind, values, thresholds in [("vasya", scores, (.5, .8, .9, .95, .99)),
                                         ("ezh", raw, (.518,))]:
            if values is None:
                continue
            idx = np.searchsorted(t, boundaries, side="right")
            peaks = np.array([values[a:b].max(initial=0) for a, b in zip(idx, idx[1:])])
            for cutoff in thresholds:
                hits = peaks > cutoff
                print(json.dumps(dict(name=kind, dataset=path.stem, samples=len(rows), cutoff=cutoff,
                                      missed=np.flatnonzero(expected & ~hits).tolist(),
                                      false=int((hits & ~expected).sum()),
                                      false_indices=np.flatnonzero(hits & ~expected).tolist(),
                                      startup=bool(values[:idx[0]].max() > cutoff),
                                      cpu=round(time.process_time() - start, 3),
                                      rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)), flush=True)


class Harvard:
    """Окна по секунде с шагом 160 мс. Предобработка из обучающего примера Harvard."""
    predict = None

    def __init__(self):
        if Harvard.predict is None:
            import tensorflow as tf
            import tf_keras as keras
            from tensorflow.lite.experimental.microfrontend.python.ops import audio_microfrontend_op

            filename = HK / "embed.h5"
            if filename.exists():
                net = keras.models.load_model(filename, compile=False)
            else:
                base = keras.models.load_model(HK / "multilingual_context_73_0.8011", compile=False)
                net = keras.Model(base.inputs, base.get_layer("dense_2").output)
                net.save(filename, include_optimizer=False)

            def mel(wav):
                return audio_microfrontend_op.audio_microfrontend(
                    wav, sample_rate=16000, window_size=30, window_step=20, num_channels=40,
                    out_scale=1, out_type=tf.float32) * (10.0 / 256.0)

            @tf.function(input_signature=[tf.TensorSpec([None, 16000], tf.int16)])
            def predict(batch):
                x = tf.map_fn(mel, batch, fn_output_signature=tf.TensorSpec((49, 40), tf.float32))
                return net(x[:, :, :, None], training=False)

            Harvard.predict = staticmethod(predict)

    def extract(self, pcm: np.ndarray) -> tuple:
        frames = np.lib.stride_tricks.sliding_window_view(pcm, 16000)[::2560]
        blocks = [self.predict(frames[i:i + 128]).numpy() for i in range(0, len(frames), 128)]
        return np.arange(len(frames)) * 2560 + 16000, np.concatenate(blocks), None


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", choices=["harvard", "gigaedge"])
    parser.add_argument("action", choices=["train", "test"])
    parser.add_argument("--manifest", type=Path, nargs="+", help="Другие WAV только для проверки")
    args = parser.parse_args()
    engine, target = (Harvard, HK) if args.name == "harvard" else (Spotter, GE)
    if args.action == "train":
        learn(engine, target)
    else:
        evaluate(engine, target, args.manifest or TESTS)
