"""Статусная строка: форматирование, сбор данных из подменённого sysfs, отрисовка."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

from core.states import AssistantState  # noqa: E402
from statusbar.model import (MicState, NetKind, StatusModel, SystemStatus, format_clock,  # noqa: E402
                             format_rate, format_temp, wifi_bars)
from statusbar.monitor import SystemMonitor, parse_nmcli_wifi, parse_proc_wireless  # noqa: E402


class FormatTest(unittest.TestCase):
    def test_rate(self) -> None:
        for bps, text in ((0, "0 Б/с"), (999, "999 Б/с"), (1500, "1,5 КБ/с"), (12_345, "12 КБ/с"),
                          (2_400_000, "2,4 МБ/с"), (999_000_000, "999 МБ/с"), (3e9, "3,0 ГБ/с")):
            self.assertEqual(format_rate(bps), text)

    def test_clock_russian(self) -> None:
        t = time.struct_time((2026, 11, 9, 7, 5, 0, 0, 313, 0))  # понедельник
        self.assertEqual(format_clock(t), ("пн, 9 нояб.", "07:05"))

    def test_temp_only_when_hot(self) -> None:
        self.assertIsNone(format_temp(49.0))
        self.assertIsNone(format_temp(None))
        self.assertEqual(format_temp(74.6), "75 °C")

    def test_wifi_bars(self) -> None:
        self.assertEqual([wifi_bars(s) for s in (None, 0, 20, 50, 70, 100)], [0, 0, 1, 2, 3, 4])

    def test_nmcli(self) -> None:
        out = "no:40:Neighbour\nyes:67:Home\\:5G\n"
        self.assertEqual(parse_nmcli_wifi(out), ("Home:5G", 67))
        self.assertIsNone(parse_nmcli_wifi("no:40:x\n"))

    def test_proc_wireless(self) -> None:
        text = ("Inter-| sta-|   Quality\n face | tus | link level noise\n"
                " wlan0: 0000   49.  -61.  -256        0      0      0      0      0        0\n")
        self.assertEqual(parse_proc_wireless(text, "wlan0"), 70)
        self.assertIsNone(parse_proc_wireless(text, "wlan1"))


class MonitorTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.model = StatusModel()
        self.mon = SystemMonitor(self.model, sys_root=str(self.root), run_nmcli=False)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def iface(self, name: str, state: str, rx: int, tx: int, wireless: bool = False) -> None:
        d = self.root / "sys/class/net" / name
        (d / "statistics").mkdir(parents=True, exist_ok=True)
        (d / "device").mkdir(exist_ok=True)
        if wireless:
            (d / "wireless").mkdir(exist_ok=True)
        (d / "operstate").write_text(state + "\n")
        (d / "statistics/rx_bytes").write_text(str(rx))
        (d / "statistics/tx_bytes").write_text(str(tx))

    def test_ethernet_rates_temp_mic(self) -> None:
        self.iface("eth0", "up", 1000, 500)
        self.iface("wlan0", "down", 0, 0, wireless=True)
        (self.root / "sys/class/thermal/thermal_zone0").mkdir(parents=True)
        (self.root / "sys/class/thermal/thermal_zone0/temp").write_text("49000\n")
        st = self.mon.poll(10.0)
        self.assertEqual((st.net, st.net_name, st.rx_bps), (NetKind.ETHERNET, "Ethernet", 0.0))
        self.assertEqual(st.temp_c, 49.0)
        self.assertFalse(st.mic_present)
        self.iface("eth0", "up", 3000, 1500)
        st = self.mon.poll(12.0)
        self.assertEqual((st.rx_bps, st.tx_bps), (1000.0, 500.0))
        (self.root / "dev/snd").mkdir(parents=True)
        (self.root / "dev/snd/pcmC1D0c").touch()
        self.assertTrue(self.mon.poll(13.0).mic_present)
        self.assertEqual(self.model.snapshot()[0].net, NetKind.ETHERNET)

    def test_wifi_from_proc(self) -> None:
        self.iface("wlan0", "up", 0, 0, wireless=True)
        (self.root / "proc/net").mkdir(parents=True)
        (self.root / "proc/net/wireless").write_text(" wlan0: 0000   35.  -70.  -256 0 0 0 0 0 0\n")
        st = self.mon.poll(1.0)
        self.assertEqual((st.net, st.net_name, st.wifi_signal), (NetKind.WIFI, "Wi-Fi", 50))

    def test_no_network_and_empty_root(self) -> None:
        st = self.mon.poll(1.0)
        self.assertEqual(st.net, NetKind.NONE)
        self.assertIsNone(st.temp_c)


class RenderTest(unittest.TestCase):
    def test_activity_lifetime_and_priority(self):
        from statusbar.render import build_content
        model = StatusModel()
        model.set_mic_live(True)
        S = AssistantState

        def label(state=S.IDLE, **kw):
            bar = build_content(*model.snapshot(), state, True, time.localtime(), **kw)
            return bar.activity[0]

        with patch("statusbar.model.time.monotonic", return_value=1) as clock:
            self.assertEqual(label(), "Ждёт «Вася»")
            self.assertEqual(label(S.LISTENING), "Слушает")
            for code, expected in [("hearing", "Слышит речь"), ("recognizing", "Распознаёт"),
                                   ("asr_error", "Ошибка распознавания"), ("unclear", "Не разобрал речь"),
                                   ("checking", "Проверяет голос"), ("other_voice", "Голос не совпал"),
                                   ("no_wake", "Не услышал имя")]:
                model.set_speech(code)
                model.set_system(SystemStatus(mic_present=True))
                self.assertEqual(label(), expected)
            model.set_speech(["not a code"])
            model.set_speech("unsupported")
            self.assertEqual(label(), "Не услышал имя")
            self.assertEqual(label(S.THINKING), "Думает")
            self.assertEqual(label(S.SPEAKING), "Не услышал имя")
            self.assertEqual(label(S.OFFLINE), "Нет связи")
            self.assertEqual(label(muted=True), "Микрофон выключен")
            clock.return_value = 3.6
            self.assertEqual(label(S.SPEAKING), "Говорит")
            self.assertEqual(label(S.LISTENING), "Слушает")
            self.assertEqual(label(), "Ждёт «Вася»")

    def test_content_and_draw(self) -> None:
        import pygame
        from statusbar.render import ServerLink, StatusBar, build_content
        pygame.display.init()
        pygame.font.init()
        S = AssistantState
        now = time.localtime()
        sysst = SystemStatus(NetKind.WIFI, "Home", 80, 2048, 10, 75.0, True)
        c = build_content(sysst, 23.4, S.LISTENING, True, now)
        self.assertEqual((c.link, c.rtt_ms, c.mic, c.bars, c.temp), (ServerLink.ONLINE, 23,
                                                                     MicState.ON, 4, "75 °C"))
        self.assertEqual(build_content(sysst, 23.4, S.OFFLINE, True, now).rtt_ms, None)
        self.assertEqual(build_content(sysst, None, S.IDLE, False, now).link, ServerLink.UNKNOWN)
        self.assertIs(build_content(SystemStatus(), None, S.LISTENING, True, now).mic,
                      MicState.ABSENT)
        screen = pygame.Surface((1280, 720), 0, 32)
        bar = StatusBar()
        for st in (S.IDLE, S.CONNECTING, S.OFFLINE):
            for net in (SystemStatus(), sysst, SystemStatus(NetKind.ETHERNET, "Ethernet")):
                bar.draw(screen, build_content(net, 5.0, st, True, now))
        self.assertEqual(bar.height(720), 36)
        for size in [(320, 240), (640, 480), (1280, 720), (1920, 1080)]:
            narrow = SystemStatus(NetKind.WIFI, "П" * 24, 85, 125000, 8000, 80, True, True, "asr_error")
            c = build_content(narrow, 125.7, S.IDLE, True, now)
            bar.draw(pygame.Surface(size), c)
            self.assertEqual(c.activity[0], "Ошибка распознавания")


if __name__ == "__main__":
    unittest.main()
