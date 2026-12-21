"""Локальный эксперимент с последним слоем Kuza 04-a. Запуск из корня проекта."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from ai_edge_litert import schema_py_generated as schema
from ai_edge_litert.interpreter import Interpreter, OpResolverType
import numpy as np
from pymicro_features import MicroFrontend
from scipy.io import wavfile
from sklearn.linear_model import LogisticRegression
from test_mww import run_inference

ROOT = Path(__file__).resolve().parent / ".local-asr"
WORK = ROOT / "ru-model"
BASE = WORK / "release/Kuza_microwakeword_finetune_sp_lp.tflite"
EXPECTED = "f141a17fd08a66d0898ce120f9f0c836b37dd6b411f085b327ac1dea52ae3758"
PIPER = ROOT / "mww-training/pilot/training/output/ru_vasya"
BACKGROUND = ROOT / "mww/control/train.jsonl"


def extract(model: bytes) -> tuple[list[np.ndarray], np.ndarray]:
    """Сохраняем 17 x 64 признаков перед полносвязным слоем каждые 30 мс."""
    engine = Interpreter(
        model_content=model, num_threads=1, experimental_preserve_all_tensors=True,
        experimental_op_resolver_type=OpResolverType.BUILTIN_WITHOUT_DEFAULT_DELEGATES,
    )
    engine.allocate_tensors()
    frontend = MicroFrontend()
    frames = []

    def feed(pcm: bytes) -> np.ndarray:
        features = []
        for offset in range(0, len(pcm) - 319, 320):
            frame = frontend.process_samples(pcm[offset:offset + 320])
            if frame is None or not len(frame.features):
                continue
            frames.append(list(frame.features))
            if len(frames) == 3:
                run_inference(engine, np.array(frames, dtype=np.float32))
                frames.clear()
                features.append(engine.get_tensor(88)[0])
        return np.array(features)

    feed(bytes(64000))
    backgrounds = []
    for line in BACKGROUND.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if row["wake"] is not False:
            raise ValueError("В обучающем фоне обнаружено обращение")
        backgrounds.append(BACKGROUND.parent / row["audio"])

    words = sorted((PIPER / "positive_train").glob("*.wav"))
    other = sorted((PIPER / "negative_train").glob("*.wav"))
    if (len(words), len(other), len(backgrounds)) != (640, 320, 1000):
        raise ValueError("Для повтора нужны 640 обращений, 320 других фраз Piper и 1000 фонов")
    positives, negatives = [], []
    for label, paths in [
        (False, backgrounds + other),
        (True, words),
    ]:
        for path in paths:
            sr, samples = wavfile.read(path)
            if sr != 16000 or samples.ndim != 1 or samples.dtype != np.int16:
                raise ValueError("Нужен PCM16 mono 16 кГц")
            features = feed(samples.tobytes() + bytes(22400))
            if label:
                positives.append(features[16:])
            else:
                negatives.append(features[::5])
        print("Обращения" if label else "Фон", len(paths), flush=True)
    return positives, np.concatenate(negatives)


def fit(positives: list[np.ndarray], negatives: np.ndarray, scale: float) -> tuple[np.ndarray, float]:
    """Для каждого обращения выбираем семь соседних оценок с наибольшим средним."""
    def decode(values: np.ndarray) -> np.ndarray:
        return (values.astype(np.float32) + 128) * scale

    samples = [decode(x) for x in positives]
    background = decode(negatives)
    center = background.mean(axis=0)
    # Начинаем через 100 мс после конца WAV с учётом 700 мс паузы.
    anchors = [max(0, len(x) - 20) for x in samples]
    for _ in range(4):
        selected = np.concatenate([x[i:i + 7] for x, i in zip(samples, anchors)])
        x_train = np.concatenate([background, selected])
        y_train = np.arange(len(x_train)) >= len(background)
        classifier = LogisticRegression(C=0.1, max_iter=1500)
        classifier.fit(x_train - center, y_train)
        weights = classifier.coef_[0]
        anchors = [int(np.argmax(np.convolve(x @ weights, np.ones(7), "valid"))) for x in samples]
    return weights, float(classifier.intercept_[0] - center @ weights)


def main() -> None:
    data = BASE.read_bytes()
    if hashlib.sha256(data).hexdigest() != EXPECTED:
        raise ValueError("Ожидается оригинал Kuza 04-a")
    positives, negatives = extract(data)
    output = bytearray(data)
    model = schema.Model.GetRootAsModel(output, 0)
    graph = model.Subgraphs(0)
    # В проверенном по SHA-256 графе 88 - вход классификатора, 21 и 20 - веса и смещение.
    feature_scale = graph.Tensors(88).Quantization().Scale(0)
    weights, bias = fit(positives, negatives, feature_scale)
    weight_scale = float(np.max(np.abs(weights))) / 127
    bias_scale = weight_scale * feature_scale
    for index, scale, values in [
        (21, weight_scale, np.rint(weights / weight_scale).astype(np.int8)),
        (20, bias_scale, np.rint([bias / bias_scale]).astype("<i4")),
    ]:
        tensor = graph.Tensors(index)
        tensor.Quantization().ScaleAsNumpy()[0] = scale
        model.Buffers(tensor.Buffer()).DataAsNumpy()[:] = values.view(np.uint8)

    path = WORK / "vasya.tflite"
    path.write_bytes(output)
    config = {"wake_word": "Вася", "model": path.name, "micro": {
        "probability_cutoff": 0.85, "feature_step_size": 10, "sliding_window_size": 5,
    }}
    path.with_suffix(".json").write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    print(hashlib.sha256(output).hexdigest())


if __name__ == "__main__":
    main()
