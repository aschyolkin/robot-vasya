"""Поведение фильтра при расхождении с ASR и сохранение обычного пути."""
import unittest
from unittest.mock import Mock, patch

from server.core.config import Settings
from server.services.edge import EndpointVad, WakeMonitor
from server.services.vad import VadSegment
from . import test_handsfree as hf


class GateTest(unittest.TestCase):
    def test_scope_of_peak_and_fail_open(self):
        net = Mock()
        net.feed.side_effect = [0.8, 0, 0, 0.9, 0, RuntimeError()]
        with patch("server.services.edge_models.GigaWake", return_value=net):
            w = WakeMonitor(Settings(wake_mode="gigaedge"), {})
        w.feed(bytes(1920), False, False)
        w.feed(bytes(16000), False, False)
        self.assertFalse(w.allow(w.feed(bytes(1920), True, True)))
        w.feed(bytes(1920), True, False)
        self.assertTrue(w.allow(w.feed(bytes(64000), False, True)))
        self.assertTrue(w.allow(w.feed(bytes(1920), False, True)))
        self.assertEqual(w.stats, {"wake_filtered": 1, "wake_gigaedge_errors": 1})

    def test_early_end_requires_both_models(self):
        normal = Mock(speech=True)
        normal.accept.return_value = []
        early = Mock(speech=False)
        segment = VadSegment(b"abc", 1)
        early.accept.side_effect = [[segment], []]
        endpoint = Mock()
        endpoint.feed.side_effect = [0.6, 0.96]
        vad = EndpointVad(normal, early, endpoint, 0.95, {})
        self.assertEqual(vad.accept(bytes(1920)), [])
        self.assertIs(vad.accept(bytes(1920))[0], segment)
        self.assertEqual(vad.stats, {"eou_early": 1})

    def test_resumed_speech_and_endpoint_failure_keep_normal_boundary(self):
        for failure in (False, True):
            with self.subTest(failure=failure):
                normal = Mock(speech=True)
                normal.accept.side_effect = [[], [], [b"full"]]
                early = Mock(speech=False)
                early.accept.side_effect = [[b"cut"], []]
                endpoint = Mock()
                endpoint.feed.side_effect = [.1, RuntimeError() if failure else .99]
                vad = EndpointVad(normal, early, endpoint, .95, {})
                self.assertEqual(vad.accept(bytes(1920)), [])
                early.speech = True
                self.assertEqual(vad.accept(bytes(1920)), [])
                self.assertEqual(vad.accept(bytes(1920)), [b"full"])

    def test_return_from_busy_keeps_whole_utterance(self):
        normal = Mock(speech=True)
        normal.accept.side_effect = [[], [], [b"full"], []]
        early = Mock(speech=False)
        early.accept.return_value = [b"tail"]
        endpoint = Mock()
        endpoint.feed.return_value = .99
        vad = EndpointVad(normal, early, endpoint, .95, {})
        vad.bypass(True)
        vad.accept(bytes(32000))
        vad.bypass(False)
        self.assertEqual(vad.accept(bytes(1920)), [])
        normal.speech = False
        vad.bypass(False)
        self.assertEqual(vad.accept(bytes(16000)), [b"full"])
        normal.reset.assert_not_called()
        vad.bypass(False)
        self.assertTrue(vad.enabled)

    def test_reset_failure_keeps_silero(self):
        normal = Mock(speech=False)
        normal.accept.return_value = [b"full"]
        endpoint = Mock()
        endpoint.reset.side_effect = RuntimeError()
        vad = EndpointVad(normal, Mock(), endpoint, .95, {})
        self.assertEqual(vad.accept(bytes(1920)), [b"full"])
        self.assertEqual(vad.stats, {"eou_errors": 1})

    def test_env(self):
        cfg = Settings.from_env({"VASYA_WAKE_MODE": "livekit", "VASYA_WAKE_LIVEKIT": "0.3",
                                 "VASYA_EOU_ENABLED": "true"})
        self.assertEqual((cfg.wake_mode, cfg.wake_livekit, cfg.eou_enabled), ("livekit", .3, True))
        with self.assertRaises(SystemExit):
            Settings.from_env({"VASYA_WAKE_MODE": "typo"})


class HandsFreeEdgeTest(unittest.IsolatedAsyncioTestCase):
    make = hf.HandsFreeTest.make
    say = hf.HandsFreeTest.say
    on = hf.HandsFreeTest.on
    settle = hf.HandsFreeTest.settle

    async def test_debug_without_timing_redacts_secrets(self):
        c = self.make([], debug_asr_text=True, timing=False)
        c._redact_secrets = ("private-token",)
        with self.assertLogs("server.core.handsfree", level="WARNING") as logs:
            c._debug_text("Вася private-token", .5, "test")
        self.assertNotIn("private-token", str(logs.output))

    async def test_shadow_never_blocks_and_counts_against_text(self):
        c = self.make(["фон", "Вася"], wake_mode="shadow")
        with patch("server.services.edge_models.GigaWake") as giga, patch("server.services.edge_models.LiveWake") as live:
            giga.return_value.feed.return_value = 0.95
            live.return_value.feed.return_value = 0.0
            await self.on(c)
            await self.say(c)
            await self.say(c)
        for key in ("gigaedge_extra", "gigaedge_hit", "livekit_quiet", "livekit_miss"):
            self.assertEqual(c.stats["wake_" + key], 1)
        self.assertEqual(hf.HandsFreeTest.stt(self), ["Вася"])
        self.assertTrue(self.t.audio)

    async def test_gate_bypassed_for_followup(self):
        c = self.make(["продолжение"], wake_mode="gigaedge")
        with patch("server.services.edge_models.GigaWake") as giga:
            giga.return_value.feed.return_value = 0.0
            await self.on(c)
            await self.say(c)
            self.assertEqual(c.stats["wake_filtered"], 1)
            c._open_attention()
            await self.say(c)
            self.assertEqual(hf.HandsFreeTest.stt(self), ["продолжение"])
            self.assertTrue(self.t.audio)
            self.assertEqual(c.stats["wake_filtered"], 1)

