"""Артикуляция PCM и привязка мимики к очереди воспроизведения."""

from __future__ import annotations

import asyncio
import math
import sys
import unittest
from array import array
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from net.audio import DownlinkMeter, pcm_articulation, pcm_level
from net.audio_io import AudioPlayback
from protocol import opus


def tone(hz: int, rate: int = 24000, ms: int = 60, amplitude: int = 5000) -> bytes:
    samples = array("h", (int(amplitude * math.sin(2 * math.pi * hz * k / rate))
                          for k in range(ms * rate // 1000)))
    if sys.byteorder == "big":
        samples.byteswap()
    return samples.tobytes()


class ArticulationTest(unittest.TestCase):
    def test_pause_and_missing_data(self) -> None:
        self.assertEqual(pcm_articulation(bytes(2880)), (0.0, "closed"))
        for pcm in (b"", b"x", b"\x00\x70"):
            self.assertEqual(pcm_articulation(pcm), (pcm_level(pcm), None))

    def test_equal_loudness_distinct_spectra(self) -> None:
        for rate in (16000, 24000, 48000):
            for ms in (20, 40, 60):
                with self.subTest(rate=rate, ms=ms):
                    shapes = set()
                    for hz in (200, 400, 650, 950, 1400, 2100, 3000, 5000):
                        pcm = tone(hz, rate, ms)
                        level, shape = pcm_articulation(pcm, rate)
                        self.assertEqual(level, pcm_level(pcm))
                        self.assertAlmostEqual(level, 0.766, delta=0.01)
                        shapes.add(shape)
                    self.assertEqual(shapes, {"narrow", "round", "oval", "open",
                                              "wide", "smile", "teeth", "hiss"})


@unittest.skipUnless(opus.available(), "нужен libopus")
class PlaybackSyncTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.encoder = opus.OpusEncoder(24000, 20)
        self.addCleanup(self.encoder.close)
        self.levels = []
        self.directions = []
        self.shapes = []

    def start_meter(self, player: AudioPlayback | None) -> DownlinkMeter:
        meter = DownlinkMeter(24000, 20, self.levels.append, player=player,
                              on_direction=self.directions.append,
                              on_articulation=lambda level, shape: self.shapes.append(shape))
        self.addCleanup(meter.close)
        self.run_until_cleanup(meter.run())
        return meter

    def run_until_cleanup(self, coroutine) -> None:
        task = asyncio.create_task(coroutine)

        async def cancel() -> None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        self.addAsyncCleanup(cancel)

    async def test_dropped_audio_never_drives_face(self) -> None:
        player = AudioPlayback(["cat"], max_frames=2)
        meter = self.start_meter(player)
        meter.sentence({"id": 1})
        meter.feed(self.encoder.encode(tone(200, ms=20)))
        meter.sentence({"id": 2})
        for hz in (650, 950, 2100):
            meter.feed(self.encoder.encode(tone(hz, ms=20)))
        # Метка второго предложения переживает потерю первого кадра.
        await asyncio.sleep(0)
        self.assertEqual(self.shapes, [])
        self.run_until_cleanup(player.run())
        await asyncio.wait_for(meter.wait_idle(), 2)
        self.assertEqual((player.dropped, player.frames), (2, 2))
        self.assertEqual(self.directions, [{"id": 2}])
        self.assertEqual(len(self.shapes), 3)
        self.assertEqual(self.shapes[-1], "closed")
        self.assertEqual(self.levels[-1], 0.0)

    async def test_late_levels_skip_stale_gestures(self) -> None:
        meter = self.start_meter(None)
        for index in range(3):
            meter.sentence({"id": index})
            meter.feed(self.encoder.encode(tone(650, ms=20)))
        # Цикл вернулся на два кадра позже.
        for frame in meter._levels:
            frame.due -= 0.04
        await asyncio.wait_for(meter.wait_idle(), 1)
        self.assertEqual(meter.skipped, 2)
        self.assertEqual(self.directions, [{"id": 2}])
        self.assertEqual(self.shapes[-1], "closed")

    async def test_player_failure_completes_without_gestures(self) -> None:
        player = AudioPlayback(["нет-такого-плеера-vasya"])
        meter = self.start_meter(player)
        meter.sentence({"id": 1})
        meter.feed(self.encoder.encode(tone(650, ms=20)))
        self.run_until_cleanup(player.run())
        await asyncio.wait_for(meter.wait_idle(), 2)
        self.assertEqual(self.directions, [])
        self.assertEqual(self.shapes, [])

    async def test_flush_suppresses_pending_callbacks(self) -> None:
        player = AudioPlayback(["cat"])
        meter = self.start_meter(player)
        meter.sentence({"id": 1})
        meter.feed(self.encoder.encode(tone(650, ms=20)))
        meter.flush()
        self.run_until_cleanup(player.run())
        await asyncio.wait_for(meter.wait_idle(), 2)
        self.assertEqual(self.directions, [])
        self.assertEqual(self.shapes, [None])
        self.assertEqual(self.levels, [0.0])
