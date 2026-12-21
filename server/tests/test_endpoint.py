"""Границы реплики и отзыв подсказки TinyASR."""

from unittest import TestCase
from unittest.mock import Mock

from server.bench.asr_endpoint import Detection, evaluate
from server.services.asr_stream import SpeechInput
from server.services.vad import AdaptiveVad, VadSegment


class EndpointMetricsTest(TestCase):
    def test_late_emission_does_not_merge_independent_segments(self) -> None:
        segments = [Detection(100, 800, 1500), Detection(1400, 2200, 2900)]
        result = evaluate([(segments, [(100, 800), (1400, 2200)])])
        self.assertEqual((result["cuts"], result["merges"], result["missing"]), (0, 0, 0))
        self.assertEqual((result["timed"], result["p95_ms"]), (2, 700))

    def test_cut_tail_and_split_do_not_improve_latency(self) -> None:
        result = evaluate([
            ([Detection(0, 500, 1200)], [(0, 1000)]),
            ([Detection(0, 300, 800), Detection(950, 1400, 1900)], [(0, 1400)]),
            ([Detection(0, 2200, 2900)], [(0, 800), (1400, 2200)]),
            ([Detection(0, 500, 1200)], []),
            ([], [(100, 800)]),
        ])
        self.assertEqual((result["cuts"], result["merges"], result["missing"]), (2, 1, 1))
        self.assertEqual(result["merged_boundary_rate"], 1)
        self.assertEqual(result["false_alarms"], 1)
        self.assertIsNone(result["p50_ms"])


class EndpointTest(TestCase):
    def test_early_segment_preserves_speaker_mask(self) -> None:
        normal, early = Mock(speech=True), Mock(speech=False)
        normal.accept.return_value = []
        segment = VadSegment(b"abcd", 2, start_sample=720)
        early.accept.return_value = [segment]
        vad = AdaptiveVad(normal, early)
        vad.endpoint_hint = True
        result, = vad.accept(b"cd")
        self.assertIs(result, segment)
        self.assertEqual(result.for_speaker(), b"\x00\x00cd")
        self.assertEqual(result.start_sample, 720)

    def test_normal_completion_clears_hint(self) -> None:
        normal, early = Mock(), Mock(speech=False)
        whole = VadSegment(b"whole", 2)
        normal.accept.side_effect = [[whole], []]
        early.accept.side_effect = [[], [b"new"]]
        vad = AdaptiveVad(normal, early)
        vad.endpoint_hint = True
        self.assertIs(vad.accept(b"aa")[0], whole)
        self.assertFalse(vad.endpoint_hint)
        self.assertEqual(vad.accept(b"bb"), [])

    def test_resumed_speech_overrides_old_hint(self) -> None:
        normal, early = Mock(speech=True), Mock(speech=True)
        normal.accept.side_effect = [[], [], [b"whole"]]
        early.accept.side_effect = [[b"first"], [b"second"], []]
        vad = AdaptiveVad(normal, early)
        vad.endpoint_hint = True
        self.assertEqual(vad.accept(b"aa"), [])
        early.speech = False
        self.assertEqual(vad.accept(b"bb"), [])
        self.assertEqual(vad.accept(b"cc"), [b"whole"])

    def test_stream_revokes_hint_before_early_boundary(self) -> None:
        asr = Mock(mode="live")
        stream = asr.open_stream.return_value
        audio = SpeechInput(asr)
        self.addCleanup(audio.reset)
        normal, early = Mock(speech=True), Mock(speech=False)
        vad = AdaptiveVad(normal, early)
        whole = VadSegment(b"abcdefgh", 2)
        normal.accept.side_effect = [[], [], [], [whole]]
        early.accept.side_effect = [[], [], [b"ab"], [b"cd"]]
        audio.accept(vad, b"ab")
        stream.endpoint_hint = True
        audio.accept(vad, b"cd")
        stream.endpoint_hint = False
        self.assertEqual(audio.accept(vad, b"ef"), [])
        stream.end.assert_not_called()
        stream.endpoint_hint = True
        utterance, = audio.accept(vad, b"gh")
        self.assertIs(utterance.pcm, whole)
        stream.end.assert_called_once_with()
