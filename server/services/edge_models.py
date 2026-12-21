"""Потоковые модели этапа 24. Один экземпляр на поток PCM16 LE mono 16 кГц."""

from __future__ import annotations

import ctypes
import hashlib
import math
from pathlib import Path

import numpy as np

# Номер внутреннего тензора привязан к ревизии spotter.gigaezh.1.0.0.
_HOTWORD_SHA256 = "7fffc6352d9e7ceda62c9f0ee2fbcebc89faed2331ad486dd8dec113ad8d6186"
_EMBEDDING = 2473
_WAKE_SAMPLES = 1280
_WARMUP_STEPS = 25  # 2 с тишины перед потоком, как на контроле этапа 24.


def _onnx(path: Path):
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = options.inter_op_num_threads = 1
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    options.add_session_config_entry("mlas.disable_kleidiai", "1")  # Как в клиенте LiveKit на ARM.
    return ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])


def _spotter(path: Path):
    with path.open("rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != _HOTWORD_SHA256:
            raise ValueError("Неверный SHA-256 hotword.tflite для тензора 2473")

    from ai_edge_litert.interpreter import Interpreter

    net = Interpreter(model_path=str(path), num_threads=1, experimental_preserve_all_tensors=True)
    net.allocate_tensors()
    return net


def _features(root: Path):
    func = ctypes.CDLL(str((root / "features.so").resolve())).features
    floats = np.ctypeslib.ndpointer(np.float32, flags="C_CONTIGUOUS")
    func.argtypes = [floats, ctypes.c_int, floats, ctypes.c_int, ctypes.c_int]
    func.restype = ctypes.c_int
    return func


class _Stream:
    _step_samples = _WAKE_SAMPLES
    _overlap = 0

    def reset(self) -> None:
        self._pending = b""

    def feed(self, pcm: bytes) -> float:
        """Пик за все завершённые шаги модели, 0 при неполном входе."""
        if len(pcm) % 2:
            raise ValueError("Неполный отсчёт PCM16")
        data = self._pending + pcm
        stride = self._step_samples * 2
        window = stride + self._overlap * 2
        start = 0
        peak = 0.0
        while start + window <= len(data):
            samples = np.frombuffer(data, "<i2", window // 2, start)
            peak = max(peak, self._step(samples.astype(np.float32) / 32768.0))
            start += stride
        self._pending = data[start:]
        return peak

    def _step(self, samples: np.ndarray) -> float:
        raise NotImplementedError


class _MelStream(_Stream):
    # Мел-окно 20 мс с шагом 10 мс. Последние 10 мс нужны следующему блоку.
    _overlap = 160

    def __init__(self, root: Path) -> None:
        self._extract = _features(root)
        self._mel = np.empty((self._step_samples // 160, 64), np.float32)

    def _features(self, samples: np.ndarray) -> np.ndarray:
        size = self._extract(samples, len(samples), self._mel, self._mel.size, 0)
        if size != self._mel.size:
            raise ValueError(f"Неверный размер признаков GigaEdge: {size}")
        return self._mel


class GigaWake(_MelStream):
    """Свой классификатор «Вася» на двух векторах GigaEdge каждые 80 мс."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self._net = _spotter(root / "hotword.tflite")
        with np.load(root / "head.npz", allow_pickle=False) as head:
            self._weights = head["weights"]
            self._bias = head["bias"].item()
        if self._weights.shape != (224,):
            raise ValueError("Ожидались 224 веса в head.npz")
        inputs = self._net.get_input_details()
        outputs = self._net.get_output_details()
        self._input = inputs[0]["index"]
        self._states = []
        for source, target in zip(inputs[1:], outputs[1:], strict=True):
            if source["name"].replace("state_in", "state_out") != target["name"]:
                raise ValueError("Несовместимые состояния hotword.tflite")
            self._states.append((source["index"], target["index"]))
            self._net.set_tensor(source["index"], np.zeros(source["shape"], np.float32))

        silence = np.zeros(self._step_samples + self._overlap, np.float32)
        for _ in range(_WARMUP_STEPS):
            self._step(silence)
        self._warm = [(src, self._net.get_tensor(src)) for src, _ in self._states]
        self.reset()

    def reset(self) -> None:
        super().reset()
        for src, value in self._warm:
            self._net.set_tensor(src, value)

    def _step(self, samples: np.ndarray) -> float:
        self._net.set_tensor(self._input, self._features(samples)[None])
        self._net.invoke()
        embedding = self._net.get_tensor(_EMBEDDING)
        for src, dst in self._states:
            self._net.set_tensor(src, self._net.get_tensor(dst))
        logit = float((embedding @ self._weights).max()) + self._bias
        return 1.0 / (1.0 + math.exp(-max(-80.0, logit)))


class LiveWake(_Stream):
    """Потоковый экспорт LiveKit standard v2 с классификатором «Вася»."""

    def __init__(self, root: Path) -> None:
        self._net = _onnx(root / "vasya.onnx")
        self._state = {
            arg.name: np.zeros(arg.shape, np.int64 if arg.type == "tensor(int64)" else np.float32)
            for arg in self._net.get_inputs() if arg.name != "chunk"
        }
        self._outputs = ["score", *(name + "_out" for name in self._state)]
        silence = np.zeros(self._step_samples, np.float32)
        for _ in range(_WARMUP_STEPS):
            self._step(silence)
        self._warm = self._state
        self.reset()

    def reset(self) -> None:
        super().reset()
        self._state = self._warm

    def _step(self, samples: np.ndarray) -> float:
        score, *state = self._net.run(self._outputs, {"chunk": samples[None], **self._state})
        self._state = dict(zip(self._state, state, strict=True))
        return float(score.item())


class EdgeEndpoint(_MelStream):
    """Конец реплики после обнаружения речи. После принятия решения вызвать reset()."""

    _step_samples = 1600

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self._net = _onnx(root / "eou.onnx")
        self.reset()

    def reset(self) -> None:
        super().reset()
        self._h = self._c = np.zeros((2, 1, 128), np.float32)
        self._speech = False

    def _step(self, samples: np.ndarray) -> float:
        block = self._features(samples).reshape(1, 1, 640)
        end, vad, self._h, self._c = self._net.run(
            ["eou", "vad", "hn", "cn"], {"input": block, "h0": self._h, "c0": self._c}
        )
        self._speech = self._speech or vad.item() >= 0.5
        return float(end.item()) if self._speech else 0.0
