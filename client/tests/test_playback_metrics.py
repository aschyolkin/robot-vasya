"""Проверка метрик очереди на границе отчёта воспроизведения."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from net.audio_io import AudioPlayback
from net.playback import PlaybackReport


class PlaybackMetricsTest(unittest.TestCase):
    def test_existing_queue_and_frame_loss_are_reported_per_response(self):
        player = AudioPlayback(["unused"], max_frames=2)
        player.feed(b"first")
        meter = SimpleNamespace(frames=0, skipped=0, peak_delay_ms=0.0)
        report = PlaybackReport(meter, player, 0)
        self.assertEqual(player.peak_queue, 1)
        player.feed(b"second")
        player.feed(b"third")
        meter.frames = 3
        with self.assertLogs("net.playback", level="INFO") as logs:
            report.record("session", "abort", 0, 12.5)
        self.assertIn("queue_peak=2", logs.output[0])
        self.assertIn("dropped=1", logs.output[0])
        self.assertIn("abort_to_exit_ms=12.5", logs.output[0])
        self.assertNotIn("first", logs.output[0])
