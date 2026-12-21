"""Приоритет явной разметки и контекстные ударения в GigaEdge."""
import os
from pathlib import Path
import re
from threading import Event
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from server.tts_service.accent import SileroAccent
from server.tts_service.app import SegmentIn, SileroEngine, VoiceConfig, create_app, create_engine
from server.tts_service.gigaedge_text import Stresser, phrases
from .accent_cases import COMMON, HOMOGRAPHS


class SileroAccentTest(TestCase):
    def setUp(self):
        self.engine = SileroEngine.__new__(SileroEngine)
        self.engine.cfg = VoiceConfig(ruaccent=True)
        self.engine.stresser = SileroAccent()
        self.model = self.engine.stresser.accent = Mock()
        self.engine._run = Mock(return_value=b"12")

    def test_before_ssml_and_preserve_explicit_stress(self):
        self.model.process_all.return_value = "з+амок & зам+ок."
        self.engine.synthesize("Замок & з+амок.")
        self.engine._run.assert_called_once_with({"ssml_text":
            '<speak><prosody pitch="low">З+амок &amp; з+амок.</prosody></speak>'})

    def test_keep_breaks_and_pitch(self):
        self.model.process_all.return_value = "зам+ок?"
        segments = [SegmentIn(text="Замок?", pitch_step=1), SegmentIn(break_ms=200)]
        self.engine.synthesize_segments(segments, Event())
        self.engine._run.assert_called_once_with({"ssml_text":
            '<speak><prosody pitch="medium">Зам+ок?</prosody> <break time="200ms"/></speak>'})
        self.assertEqual(segments[0].text, "Замок?")

    def test_fallback_on_bad_prediction(self):
        self.model.process_all.side_effect = [RuntimeError(), "подмена", "нёбо"]
        with self.assertLogs("server.tts_service.accent"):
            for _ in range(3):
                self.assertEqual(self.engine.stresser.mark("Небо"), "Небо")
        self.assertEqual(self.engine.stresser.accent_errors, 2)


class RuaccentTest(TestCase):
    def setUp(self) -> None:
        self.s = Stresser.__new__(Stresser)
        self.s.overrides = {"ютуб": "ют+уб"}
        self.s.accent = Mock()
        self.s.accent_errors = 0
        self.s.yo = Mock()
        self.s.yo.marks.return_value = []
        self.s.stress = Mock()
        self.s.stress.marks.return_value = [1]

    def test_whole_normalized_phrase_preserves_manual_stress_and_names(self):
        phrase, = phrases("М+ука, мука́, ёжик, ютуб, замок и 2!")
        self.s.accent.process_all.return_value = "мук+а, м+ука, +ежик, +ютуб, зам+ок и два!"
        self.assertEqual(self.s.mark(phrase), "мУка, мукА, Ёжик, ютУб, замОк и два!")
        self.s.accent.process_all.assert_called_once_with("мука, мука, ёжик, ютуб, замок и два!")

    def test_yo_and_context(self):
        self.s.accent.process_all.return_value = "ёжик и з+амок."
        self.s.yo.marks.side_effect = lambda word: [0] if word == "ежик" else []
        self.assertEqual(self.s.mark("ежик и замок."), "Ёжик и зАмок.")
        self.s.accent.process_all.return_value = "нёбо."
        self.assertEqual(self.s.mark("небо."), "нЕбо.")

    def test_invalid_result_or_exception_preserves_input_and_retries(self):
        self.s.accent.process_all.side_effect = ["за+мена!", RuntimeError("private"), "зам+ок."]
        with self.assertLogs("server.tts_service.accent") as logs:
            self.assertEqual(self.s.mark("замок."), "зАмок.")
            self.assertEqual(self.s.mark("замок."), "зАмок.")
        self.assertNotIn("private", str(logs.output))
        self.assertEqual(self.s.accent_errors, 2)
        self.assertEqual(self.s.mark("замок."), "замОк.")

    def test_environment(self):
        with patch.dict(os.environ, {"VASYA_TTS_RUACCENT": "true", "VASYA_TTS_RUACCENT_MODEL": "/test"}, clear=True):
            cfg = VoiceConfig.from_env()
            self.assertTrue(cfg.ruaccent)
            self.assertEqual(cfg.ruaccent_model, Path("/test"))
            os.environ["VASYA_TTS_RUACCENT"] = "typo"
            with self.assertRaises(ValueError):
                VoiceConfig.from_env()


@skipUnless(os.getenv("VASYA_TEST_GIGAEDGE_MODEL") and os.getenv("VASYA_TEST_RUACCENT_MODEL"),
            "Для проверки нужны GigaEdge и RUAccent")
class RealRuaccentTest(TestCase):
    def test_context_and_synthesis(self):
        cfg = VoiceConfig(engine="gigaedge", ruaccent=True, threads=2,
                          gigaedge_model=Path(os.environ["VASYA_TEST_GIGAEDGE_MODEL"]),
                          ruaccent_model=Path(os.environ["VASYA_TEST_RUACCENT_MODEL"]))
        engine = create_engine(cfg)
        yo_cases = (("небо над нами.", "нЕбо"), ("красный берет лежит на столе.", "берЕт"),
                    ("вода стекла в яму.", "стеклА"), ("ее зовут алена.", "алЁна"))
        for phrase, expected in HOMOGRAPHS + COMMON + yo_cases:
            with self.subTest(word=expected):
                self.assertIn(expected, re.findall("[а-яёА-ЯЁ]+", engine.stresser.mark(phrase)))
        self.assertEqual(engine.stresser.mark("у двери стоит охранник."), "у двЕри стоИт охрАнник.")
        self.assertIn("дверИ", engine.stresser.mark("у двери\u0301 стоит охранник."))
        with TestClient(create_app(lambda: engine, cfg)) as client:
            response = client.post("/v1/synthesize", json={"text": "На двери висит замок."})
            self.assertEqual(response.status_code, 200)
            self.assertGreater(len(response.content), 24000)
            state = client.get("/health/ready").json()
            self.assertTrue(state["ruaccent"])
            self.assertEqual(state["accent_errors"], 0)
