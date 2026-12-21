"""Симулятор протокола: сервер и клиент по сценарию проходят все сценарии друг против друга.

Нужен пакет websockets (на ПК — ~/robot/.venv). Без него тесты пропускаются с причиной.
"""

from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

try:
    import websockets  # noqa: F401
except ImportError:  # pragma: no cover
    websockets = None

FIX = ROOT / "tests" / "fixtures" / "protocol" / "scenarios"


@unittest.skipIf(websockets is None, "нет пакета websockets")
class SimulatorTest(unittest.IsolatedAsyncioTestCase):
    async def _pair(self, scenario, **client_kw):
        from protocol.simulator import ScenarioServer, run_client
        srv = ScenarioServer(scenario, time_scale=0, step_timeout=3)
        async with await srv.start() as server:
            port = server.sockets[0].getsockname()[1]
            rep = await run_client(f"ws://127.0.0.1:{port}/ws", scenario, time_scale=0,
                                   step_timeout=3, **client_kw)
            await asyncio.wait_for(srv.done.wait(), 3)
        return srv.report, rep

    async def test_all_scenarios(self) -> None:
        from protocol import scenario
        for path in sorted(FIX.glob("*.json")):
            with self.subTest(path.name):
                sc = scenario.load(path)
                srv, cli = await self._pair(sc)
                self.assertEqual(srv.errors, [])
                self.assertEqual(cli.errors, [])
                self.assertEqual(srv.steps_done, len(sc.steps))
                self.assertEqual(cli.steps_done, len(sc.steps))
                frames = {who: sum(s.frames for s in sc.steps if s.audio_from == who)
                          for who in ("client", "server")}
                self.assertEqual(srv.audio_received, frames["client"])
                self.assertEqual(cli.audio_received, frames["server"])
        reconnect = scenario.load(FIX / "disconnect_reconnect.json")
        srv, _ = await self._pair(reconnect)
        self.assertEqual(srv.connections, 2)

    async def test_bad_token_rejected(self) -> None:
        from protocol import scenario
        sc = scenario.load(FIX / "full_cycle.json")
        with self.assertLogs("protocol.simulator", "ERROR"):
            srv, cli = await self._run_rejected(sc, token="wrong")
        self.assertEqual(srv.connections, 0)
        self.assertTrue(any("401" in e for e in cli.errors), cli.errors)

    async def _run_rejected(self, sc, **kw):
        from protocol.simulator import ScenarioServer, run_client
        srv = ScenarioServer(sc, time_scale=0, step_timeout=1)
        async with await srv.start() as server:
            port = server.sockets[0].getsockname()[1]
            rep = await run_client(f"ws://127.0.0.1:{port}/", sc, time_scale=0, step_timeout=1,
                                   **kw)
        return srv.report, rep

    async def test_wrong_client_message_detected(self) -> None:
        from protocol import scenario
        from protocol.simulator import ScenarioServer, run_client
        good = scenario.load(FIX / "full_cycle.json")
        data = {"steps": [{"client": {"type": "hello", "version": 1, "transport": "websocket",
                                      "audio_params": {"format": "opus", "sample_rate": 16000,
                                                       "channels": 1, "frame_duration": 20}}}]}
        srv = ScenarioServer(good, time_scale=0, step_timeout=1)
        with self.assertLogs("protocol.simulator", "ERROR"):
            async with await srv.start() as server:
                port = server.sockets[0].getsockname()[1]
                await run_client(f"ws://127.0.0.1:{port}/", scenario.parse(data), time_scale=0,
                                 step_timeout=1)
                await asyncio.wait_for(srv.done.wait(), 2)
        self.assertTrue(srv.report.errors and "ждали" in srv.report.errors[0])

    async def test_audio_outside_listening_detected(self) -> None:
        from protocol import scenario
        sc = scenario.load(FIX / "full_cycle.json")
        # клиент шлёт аудио сразу после hello, не отправив listen start
        steps = [{"client": sc.steps[0].message.to_dict()},
                 {"audio": {"from": "client", "frames": 2}}]
        from protocol.simulator import ScenarioServer, run_client
        srv = ScenarioServer(scenario.parse({"steps": steps}), time_scale=0, step_timeout=1)
        with self.assertLogs("protocol.simulator", "ERROR"):
            async with await srv.start() as server:
                port = server.sockets[0].getsockname()[1]
                await run_client(f"ws://127.0.0.1:{port}/", scenario.parse({"steps": steps}),
                                 time_scale=0, step_timeout=1)
                await asyncio.wait_for(srv.done.wait(), 2)
        self.assertTrue(any("вне LISTENING" in e for e in srv.report.errors))


if __name__ == "__main__":
    unittest.main()
