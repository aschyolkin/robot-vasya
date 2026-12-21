"""Разметка интонации LLM -> сегменты TTS; субтитры без разметки; SSML сервиса — из белого списка."""

import unittest

from server.providers.silero_http import SileroHttpTts
from server.services.speech_markup import PAUSE_MS, Segment, parse, plain_text
from server.tts_service.app import SegmentIn, ssml_from_segments


class MarkupTest(unittest.TestCase):
    def test_parse(self) -> None:
        segs = parse("Я тронут. [пауза] {-Почти.}")
        self.assertEqual(segs, [Segment("Я тронут. "), Segment(break_ms=PAUSE_MS), Segment("Почти.", -1, "slow")])
        self.assertEqual(parse("{+Гениальная} идея")[0], Segment("Гениальная", 2, "slow"))
        self.assertEqual(parse("{>быстро}")[0].rate, "fast")

    def test_plain_text(self) -> None:
        self.assertEqual(plain_text("О да. [пауза] {+Гениальная} идея, {-чего мелочиться}."),
                         "О да. Гениальная идея, чего мелочиться.")
        self.assertEqual(plain_text("битая {+разметка и [пауза"), "битая разметка и")
        self.assertEqual(plain_text("[пауза]"), "")

    def test_provider_body(self) -> None:
        t = SileroHttpTts("http://tts:8001")
        self.assertEqual(t.request_body("Сейчас 14:35."), {"text": "Сейчас четырнадцать тридцать пять."})
        body = t.request_body("О да. [пауза] {+Гениальная} идея.")
        self.assertEqual(body["segments"][0], {"text": "О! Да.", "pitch_step": 0, "rate": None})
        self.assertEqual(body["segments"][1], {"break_ms": PAUSE_MS})
        self.assertEqual(body["segments"][2], {"text": "Гениальная", "pitch_step": 2, "rate": "slow"})
        self.assertIsNone(t.request_body("[пауза]"))

    def test_service_ssml_whitelist_and_escape(self) -> None:
        segs = [SegmentIn(text="a<b>&", pitch_step=2, rate="slow"), SegmentIn(break_ms=300),
                SegmentIn(text="низко", pitch_step=-2)]
        self.assertEqual(ssml_from_segments(segs, "low"),
                         '<speak><prosody pitch="high" rate="slow">a&lt;b&gt;&amp;</prosody> '
                         '<break time="300ms"/> <prosody pitch="x-low">низко</prosody></speak>')
        with self.assertRaises(ValueError):
            SegmentIn(text="x", rate='slow" pitch="x-high')
        with self.assertRaises(ValueError):
            SegmentIn(break_ms=100000)


if __name__ == "__main__":
    unittest.main()
