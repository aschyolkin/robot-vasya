"""Потоковые состояния проверяются без весов. Для настоящих моделей задать VASYA_TEST_EDGE_DIR."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import wave

import numpy as np

from server.services import edge_models as edge


class EdgeModelTest(unittest.TestCase):
    def test_live_warm_state_remainder_peak_and_reset(self) -> None:
        net = Mock()
        net.get_inputs.return_value = [
            SimpleNamespace(name="chunk"),
            SimpleNamespace(name="step", shape=[1], type="tensor(int64)"),
        ]

        def run(outputs, inputs):
            self.assertEqual(outputs, ["score", "step_out"])
            self.assertEqual(inputs["step"].dtype, np.int64)
            self.assertEqual(inputs["chunk"].shape, (1, 1280))
            return inputs["chunk"][0, 0], inputs["step"] + 1

        net.run.side_effect = run
        with patch.object(edge, "_onnx", return_value=net):
            model = edge.LiveWake(Path("."))
        self.assertEqual(net.run.call_count, 25)
        self.assertEqual(model.feed(b"\x00\x60" * 960), 0)
        self.assertEqual(model.feed(bytes(1920 * 2)), 0.75)
        self.assertEqual(net.run.call_count, 27)
        self.assertEqual(net.run.call_args.args[1]["step"].item(), 26)
        self.assertEqual(model.feed(b""), 0)
        with self.assertRaisesRegex(ValueError, "PCM16"):
            model.feed(b"\x00")
        model.reset()
        self.assertEqual(model.feed(bytes(1920)), 0)
        self.assertEqual(net.run.call_count, 27)
        model.feed(bytes(640))
        self.assertEqual(net.run.call_args.args[1]["step"].item(), 25)

    def test_endpoint_overlaps_10ms_and_ignores_end_before_speech(self) -> None:
        net = Mock()
        decisions = iter([(0.99, 0), (0.1, 0.5), (0.98, 0), (0.99, 0)])

        def run(outputs, inputs):
            self.assertEqual(inputs["input"].shape, (1, 1, 640))
            end, vad = next(decisions)
            return np.array(end), np.array(vad), inputs["h0"] + 1, inputs["c0"] + 2

        frames = []

        def extract(samples, size, mel, capacity, mode):
            self.assertEqual((size, capacity, mode), (1760, 640, 0))
            frames.append(samples)
            mel.fill(0)
            return capacity

        net.run.side_effect = run
        with patch.object(edge, "_features", return_value=extract), patch.object(edge, "_onnx", return_value=net):
            model = edge.EdgeEndpoint(Path("."))
        samples = np.arange(960 * 6, dtype="<i2")
        scores = [model.feed(part.tobytes()) for part in np.split(samples, 6)]
        self.assertEqual(scores, [0, 0, 0, 0.1, 0, 0.98])
        for i, frame in enumerate(frames):
            np.testing.assert_array_equal(frame, samples[i * 1600:i * 1600 + 1760] / 32768.0)
        self.assertTrue((net.run.call_args.args[1]["h0"] == 2).all())
        self.assertTrue((net.run.call_args.args[1]["c0"] == 4).all())
        model.reset()
        self.assertEqual(model.feed(bytes(1920)), 0)
        self.assertEqual(net.run.call_count, 3)
        self.assertEqual(model.feed(bytes(1920)), 0)
        self.assertFalse(net.run.call_args.args[1]["h0"].any())
        self.assertFalse(net.run.call_args.args[1]["c0"].any())

    def test_giga_uses_both_embeddings_and_restores_states(self) -> None:
        net = Mock()
        net.get_input_details.return_value = [
            {"index": 0}, {"index": 1, "shape": (1,), "name": "state_in"},
        ]
        net.get_output_details.return_value = [{}, {"index": 2, "name": "state_out"}]
        tensors = {2473: np.zeros((2, 224), np.float32)}
        tensors[2473][1, 1] = 2
        net.set_tensor.side_effect = tensors.__setitem__
        net.get_tensor.side_effect = tensors.__getitem__
        net.invoke.side_effect = lambda: tensors.update({2: tensors[1] + 1})
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            np.savez(root / "head.npz", weights=np.ones(224), bias=-1.0)
            with (
                patch.object(edge, "_features", return_value=Mock(return_value=512)),
                patch.object(edge, "_spotter", return_value=net),
            ):
                model = edge.GigaWake(root)
        self.assertEqual(model.feed(bytes(1920)), 0)
        self.assertAlmostEqual(model.feed(bytes(1920)), 0.73105858)
        self.assertEqual(tensors[1].item(), 26)
        self.assertEqual(tensors[0].shape, (1, 8, 64))
        model.reset()
        self.assertEqual(tensors[1].item(), 25)
        self.assertEqual(model.feed(bytes(1920)), 0)

    def test_giga_rejects_unknown_model_revision(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "hotword.tflite"
            path.write_bytes(b"other")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                edge._spotter(path)


@unittest.skipUnless(os.getenv("VASYA_TEST_EDGE_DIR"), "Для проверки с весами нужен VASYA_TEST_EDGE_DIR")
class RealEdgeTest(unittest.TestCase):
    def test_synthetic_wake_and_endpoint_in_60ms_packets(self) -> None:
        root = Path(os.environ["VASYA_TEST_EDGE_DIR"])
        wav = Path(__file__).resolve().parents[1] / "bench/.local-asr/gigaedge/vits_control/0-1-1.wav"
        with wave.open(str(wav)) as stream:
            self.assertEqual(stream.getparams()[:3], (1, 2, 16000))
            pcm = stream.readframes(stream.getnframes()) + bytes(32000)
        for detector, cutoff in ((edge.GigaWake, 0.5), (edge.LiveWake, 0.1), (edge.EdgeEndpoint, 0.95)):
            with self.subTest(model=detector.__name__):
                model = detector(root)
                peak = model.feed(pcm)
                self.assertGreater(peak, cutoff)
                model.reset()
                scores = [model.feed(pcm[i:i + 1920]) for i in range(0, len(pcm), 1920)]
                self.assertAlmostEqual(max(scores), peak, places=6)
                model.reset()
                self.assertLess(model.feed(bytes(64000)), cutoff)
