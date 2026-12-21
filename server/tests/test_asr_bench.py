"""Метрики ASR и разметка пауз без личных записей."""

import json
from unittest import IsolatedAsyncioTestCase
from unittest.mock import Mock

from server.bench.asr_bench import BPS, benchmark, distance, load_corpus, normalize, wake_offset
from server.bench.asr_endpoint import evaluate, simulated_ends
from server.providers.mock import MockAsr


class BenchmarkTest(IsolatedAsyncioTestCase):
    async def test_micro_average_and_privacy(self) -> None:
        rows = load_corpus(None)
        asr = MockAsr(["Вася время", "Вася включи докер", "Вася"])
        report = await benchmark(asr, rows, 3)
        self.assertEqual(asr.calls, 9)
        self.assertEqual(report["accuracy"]["raw"], {"wer": .4, "cer": .4, "command_exact": .5})
        self.assertEqual(report["accuracy"]["fixed"], {"wer": .2, "cer": .16, "command_exact": 1})
        self.assertEqual(report["false_wake_per_hour"], 1200)
        self.assertNotIn("вася", json.dumps(report, ensure_ascii=False).lower())

    async def test_no_activation(self) -> None:
        detector = Mock()
        detector.accept.return_value = False
        asr = MockAsr()
        report = await benchmark(asr, load_corpus(None), 3, detector)
        self.assertEqual(asr.calls, 0)
        self.assertIsNone(report["wall_rtf"])
        self.assertEqual(report["asr_s_per_hour"], 0)
        self.assertEqual(report["detector"]["missed"], 6)
        self.assertEqual(report["accuracy"]["raw"]["wer"], 1)

    def test_late_activation_trims(self) -> None:
        detector = Mock()
        detector.accept.side_effect = [False] * 19 + [True]
        self.assertEqual(wake_offset(bytes(BPS * 2), detector), BPS // 5)

    def test_edit_distance(self) -> None:
        self.assertEqual(normalize("ВасЁк, 42?!"), "васек 42")
        self.assertEqual(distance("abc", "aa"), 2)
        self.assertEqual(distance("", "xy"), 2)
        self.assertEqual(distance(["слово"], []), 1)

    def test_cut_merge(self) -> None:
        voice = [(0, 700), (1150, 1620), (2190, 2800)]
        turns = [(0, 1620), (2190, 2800)]
        fast, normal, slow = [evaluate([(simulated_ends(voice, t), turns)]) for t in (400, 500, 700)]
        self.assertEqual(fast["cut_rate"], .5)
        self.assertEqual(slow["merged_rate"], .5)
        self.assertEqual(normal["cut_rate"] + normal["merged_rate"], 0)
        self.assertEqual(normal["p95_ms"], 500)
