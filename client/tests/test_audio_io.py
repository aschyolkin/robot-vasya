"""client/02: микрофон и динамик через внешние процессы (заглушки вместо arecord/aplay), без железа."""

from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from net.audio_io import (AudioCapture, AudioDeviceError, AudioPlayback, capture_command,  # noqa: E402
                          parse_spec, playback_command)
from net.config import ClientConfig, ConfigError  # noqa: E402

FRAME = 1920      # 60 мс, 16 кГц, int16


class CommandTest(unittest.TestCase):
    def test_specs(self) -> None:
        self.assertEqual(parse_spec("alsa"), ("alsa", ""))
        self.assertEqual(parse_spec("alsa:plughw:CARD=Device,DEV=0"), ("alsa", "plughw:CARD=Device,DEV=0"))
        self.assertEqual(parse_spec("pipewire:56"), ("pipewire", "56"))
        for bad in ("", "hw:0", "alsa:$(reboot)", "alsa:a b", "pipewire:x;y", "jack"):
            with self.assertRaises(AudioDeviceError):
                parse_spec(bad)

    def test_commands(self) -> None:
        cmd = capture_command("alsa:plughw:1,0", 16000)
        self.assertEqual(cmd[:4], ["arecord", "-q", "-D", "plughw:1,0"])
        self.assertIn("S16_LE", cmd)
        self.assertEqual(capture_command("alsa", 16000)[3], "default")
        self.assertEqual(playback_command("pipewire", 24000)[:3], ["pw-play", "--rate", "24000"])
        self.assertEqual(capture_command("pipewire:56", 16000)[-3:], ["--target", "56", "-"])

    def test_config(self) -> None:
        env = {"VASYA_SERVER_URL": "ws://127.0.0.1:1/x", "VASYA_DEVICE_TOKEN": "t",
               "VASYA_AUDIO_CAPTURE": "alsa:plughw:1,0", "VASYA_AUDIO_PLAYBACK": "alsa", "VASYA_MAX_TALK_S": "10"}
        cfg = ClientConfig.from_env(env)
        self.assertEqual((cfg.capture, cfg.playback, cfg.max_talk_s), ("alsa:plughw:1,0", "alsa", 10.0))
        self.assertEqual(ClientConfig.from_env(env, capture="pipewire").capture, "pipewire")
        for key, value in (("VASYA_AUDIO_CAPTURE", "alsa:; rm"), ("VASYA_MAX_TALK_S", "99")):
            with self.assertRaises(ConfigError):
                ClientConfig.from_env({**env, key: value})


class GainTest(unittest.TestCase):
    def test_gain_clips_and_scales(self) -> None:
        from array import array
        from net.audio import apply_gain
        pcm = array("h", [0, 1000, -1000, 20000, -20000]).tobytes()
        out = array("h"); out.frombytes(apply_gain(pcm, 2.0))
        self.assertEqual(list(out), [0, 2000, -2000, 32767, -32768])      # без переполнения
        self.assertEqual(apply_gain(pcm, 1.0), pcm)
        self.assertEqual(apply_gain(b"", 3.0), b"")
        with self.assertRaises(ConfigError):
            ClientConfig(url="ws://127.0.0.1:1/x", token="t", device_id="d", client_id="c", mic_gain=50)


class CaptureTest(unittest.IsolatedAsyncioTestCase):
    async def test_frames_then_end(self) -> None:
        code = "import sys; sys.stdout.buffer.write(bytes(1920 * 2) + b'xx')"   # 2 кадра + хвост
        mic = AudioCapture([sys.executable, "-c", code], FRAME)
        await mic.start()
        a, b = await mic.read_frame(), await mic.read_frame()
        self.assertEqual((len(a), len(b), mic.frames), (FRAME, FRAME, 2))
        self.assertIsNone(await mic.read_frame())          # неполный кадр не отдаётся
        await mic.stop()
        self.assertIsNone(await mic.read_frame())

    async def test_stop_kills_running_process(self) -> None:
        mic = AudioCapture([sys.executable, "-c", "import time; time.sleep(60)"], FRAME)
        await mic.start()
        proc = mic._proc
        await mic.stop()
        self.assertIsNotNone(proc.returncode)

    async def test_missing_program(self) -> None:
        with self.assertRaises(AudioDeviceError):
            await AudioCapture(["нет-такой-программы-vasya"], FRAME).start()


class PlaybackTest(unittest.IsolatedAsyncioTestCase):
    async def test_writes_pcm_and_flush(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp, "out.raw")
            player = AudioPlayback(["sh", "-c", f'cat > "{out}"'])
            task = asyncio.create_task(player.run())
            for i in range(3):
                player.feed(bytes([i]) * 100)
            for _ in range(100):
                if player.frames == 3:
                    break
                await asyncio.sleep(0.01)
            self.assertEqual(player.frames, 3)
            proc = player._proc
            player.feed(b"z" * 100)
            await player.flush()                           # abort: очередь пуста, плеер убит
            self.assertIsNotNone(proc.returncode)
            self.assertEqual(out.read_bytes()[:300], b"\0" * 100 + b"\1" * 100 + b"\2" * 100)
            player.feed(b"n" * 10)                         # после flush плеер поднимается заново
            for _ in range(100):
                if player.frames >= 4 and out.read_bytes().endswith(b"n" * 10):
                    break
                await asyncio.sleep(0.01)
            self.assertTrue(out.read_bytes().endswith(b"n" * 10))
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.assertIsNone(player._proc)

    async def test_bounded_queue_drops_oldest(self) -> None:
        player = AudioPlayback(["cat"], max_frames=3)      # run() не запущен: очередь не разбирается
        for i in range(5):
            player.feed(bytes([i]))
        self.assertEqual((player.dropped, player._queue.qsize()), (2, 3))
        self.assertEqual(player._queue.get_nowait(), (b"\2", None))

    async def test_callbacks_only_for_frames_written(self) -> None:
        player = AudioPlayback(["cat"], max_frames=2)
        shown = []
        for i in range(3):
            player.feed(bytes([i]), lambda i=i: shown.append(i))
        self.assertEqual(shown, [])
        task = asyncio.create_task(player.run())
        try:
            await asyncio.wait_for(player.wait_idle(), 2)
            self.assertEqual(shown, [1, 2])
            self.assertEqual(player.frames, 2)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_abort_during_player_start(self) -> None:
        player = AudioPlayback(["cat"])
        entered, release = asyncio.Event(), asyncio.Event()
        original = player._spawn

        async def stalled() -> bool:
            entered.set()
            await release.wait()
            return await original()

        player._spawn = stalled
        shown = []
        task = asyncio.create_task(player.run())
        try:
            player.feed(b"old", lambda: shown.append("old"))
            await asyncio.wait_for(entered.wait(), 2)
            await player.flush()
            player.feed(b"new", lambda: shown.append("new"))
            release.set()
            await asyncio.wait_for(player.wait_idle(), 2)
            self.assertEqual(shown, ["new"])
            self.assertEqual(player.frames, 1)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_stalled_spawn_disables_sound(self) -> None:
        player = AudioPlayback(["cat"])
        stalled = asyncio.Event()

        async def hang(*args, **kwargs) -> None:
            await stalled.wait()

        player.feed(b"a")
        with patch("net.audio_io.WRITE_TIMEOUT_S", 0.02), \
                patch("net.audio_io.asyncio.create_subprocess_exec", hang):
            await asyncio.wait_for(player.run(), 1)
        await asyncio.wait_for(player.wait_idle(), 1)
        self.assertTrue(player._failed)
        self.assertEqual(player.frames, 0)

    async def test_missing_player_disables_sound(self) -> None:
        player = AudioPlayback(["нет-такого-плеера-vasya"])
        player.feed(b"a")
        await asyncio.wait_for(player.run(), 2)            # завершается сам, без исключения
        player.feed(b"b")
        self.assertEqual(player._queue.qsize(), 0)


if __name__ == "__main__":
    unittest.main()
