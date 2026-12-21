"""Экспериментальный локальный детектор. Для каждого потока нужен отдельный экземпляр."""

from pathlib import Path

from protocol.audio import UPLINK_SAMPLE_RATE


class SherpaWakeDetector:
    def __init__(self, directory: Path) -> None:
        import numpy as np
        import sherpa_onnx

        self._np = np
        self._model = sherpa_onnx.KeywordSpotter(
            tokens=str(directory / "tokens.txt"), keywords_file=str(directory / "keywords.txt"),
            encoder=str(directory / "encoder.onnx"), decoder=str(directory / "decoder.onnx"),
            joiner=str(directory / "joiner.onnx"), num_threads=1, provider="cpu",
        )
        self.reset()

    def reset(self) -> None:
        self._stream = self._model.create_stream()

    def accept(self, pcm: bytes) -> bool:
        samples = self._np.frombuffer(pcm, dtype="<i2").astype(self._np.float32) / 32768.0
        self._stream.accept_waveform(UPLINK_SAMPLE_RATE, samples)
        while self._model.is_ready(self._stream):
            self._model.decode_stream(self._stream)
            if self._model.get_result(self._stream):
                self._model.reset_stream(self._stream)
                return True
        return False
