"""Тесты общего пакета protocol/: golden fixtures, лимиты, автомат состояний, MCP.

Без внешних зависимостей: python3 -m unittest discover -s tests (из ~/robot).
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from protocol import (AssistantState, Direction, Event, InvalidTransition, ListenMode,  # noqa: E402
                      ProtocolError, Stt, Tts, TtsState, Unknown, decode, encode, transition)
from protocol import mcp, scenario  # noqa: E402
from protocol.codec import MAX_JSON_BYTES, MAX_TEXT_CHARS  # noqa: E402

FIX = ROOT / "tests" / "fixtures" / "protocol"
S = AssistantState


def _direction(name: str) -> Direction:
    return Direction.CLIENT_TO_SERVER if name.startswith("c2s_") else Direction.SERVER_TO_CLIENT


def _files(sub: str) -> list[Path]:
    files = sorted((FIX / sub).glob("*.json"))
    assert files, f"нет fixtures в {sub}"
    return files


class GoldenMessagesTest(unittest.TestCase):
    def test_roundtrip(self) -> None:
        for path in _files("messages"):
            with self.subTest(path.name):
                raw = path.read_text(encoding="utf-8")
                msg = decode(raw, _direction(path.name))
                self.assertNotIsInstance(msg, Unknown)
                self.assertEqual(json.loads(encode(msg)), json.loads(raw))

    def test_unknown_types_ignored(self) -> None:
        for path in _files("unknown"):
            with self.subTest(path.name):
                msg = decode(path.read_text(encoding="utf-8"), _direction(path.name))
                self.assertIsInstance(msg, Unknown)

    def test_invalid_rejected(self) -> None:
        for path in _files("invalid"):
            with self.subTest(path.name):
                case = json.loads(path.read_text(encoding="utf-8"))
                with self.assertRaises(ProtocolError):
                    decode(case["raw"], Direction(case["direction"]))

    def test_required_types_covered(self) -> None:
        # ТЗ §13: hello, listen start/stop, stt, llm emotion, tts start/sentence/stop, abort, MCP
        names = {p.stem for p in _files("messages")}
        for need in ("c2s_hello", "s2c_hello", "c2s_listen_start", "c2s_listen_stop", "s2c_stt",
                     "s2c_llm", "s2c_tts_start", "s2c_tts_sentence_start", "s2c_tts_stop",
                     "c2s_abort", "s2c_mcp_tools_call", "c2s_mcp_tools_call_result"):
            self.assertIn(need, names)


class CodecLimitsTest(unittest.TestCase):
    def test_invalid_direction_preserves_sentence(self) -> None:
        good = {"id": 1, "emotion": "curious", "gesture": "listen", "intensity": 1}
        for bad in ([], "nod", {}, {"id": 2}, dict(good, id=False), dict(good, id=0),
                    dict(good, id=1.0), dict(good, emotion="unknown"), dict(good, emotion=[]),
                    dict(good, gesture={}), dict(good, gesture="reboot"), dict(good, tool_calls=[]),
                    *(dict(good, intensity=i) for i in (False, "1", -0.1, 1.1, float("nan"), float("inf")))):
            with self.subTest(bad=bad):
                raw = json.dumps({"type": "tts", "state": "sentence_start", "text": "Да.", "direction": bad})
                expected = Tts("", TtsState.SENTENCE_START, "Да.")
                self.assertEqual(decode(raw, Direction.SERVER_TO_CLIENT), expected)
                self.assertEqual(encode(Tts("", TtsState.SENTENCE_START, "Да.", bad)), encode(expected))

    def test_interrupted_only_for_explicit_stop(self) -> None:
        for state in (TtsState.START, TtsState.STOP):
            for flag in (True, False, None, 1, "true"):
                raw = json.dumps({"type": "tts", "state": state.value, "interrupted": flag})
                msg = decode(raw, Direction.SERVER_TO_CLIENT)
                expected = state is TtsState.STOP and flag is True
                self.assertIs(msg.interrupted, expected)
                self.assertEqual("interrupted" in msg.to_dict(), expected)

    def test_direction_only_for_sentence(self) -> None:
        hint = {"id": 1, "emotion": "happy", "gesture": "nod", "intensity": 0}
        for state in (TtsState.START, TtsState.STOP):
            raw = json.dumps({"type": "tts", "state": state.value, "direction": hint})
            self.assertEqual(decode(raw, Direction.SERVER_TO_CLIENT), Tts("", state))
            self.assertNotIn("direction", Tts("", state, direction=hint).to_dict())
        for value in (0, 1):
            msg = Tts("", TtsState.SENTENCE_START, "Да.", dict(hint, intensity=value))
            self.assertEqual(decode(encode(msg), Direction.SERVER_TO_CLIENT), msg)

    def test_cyrillic_not_escaped(self) -> None:
        self.assertIn("Привет", encode(Stt("s", "Привет")))

    def test_frame_size_limit(self) -> None:
        big = '{"type":"stt","text":"' + "x" * MAX_JSON_BYTES + '"}'
        with self.assertRaises(ProtocolError):
            decode(big, Direction.SERVER_TO_CLIENT)
        with self.assertRaises(ProtocolError):
            decode(big.encode(), Direction.SERVER_TO_CLIENT)

    def test_text_limit(self) -> None:
        ok = json.dumps({"type": "stt", "text": "я" * MAX_TEXT_CHARS})
        self.assertIsInstance(decode(ok, Direction.SERVER_TO_CLIENT), Stt)
        bad = json.dumps({"type": "stt", "text": "я" * (MAX_TEXT_CHARS + 1)})
        with self.assertRaises(ProtocolError):
            decode(bad, Direction.SERVER_TO_CLIENT)

    def test_invalid_utf8(self) -> None:
        with self.assertRaises(ProtocolError):
            decode(b'{"type":"stt","text":"\xff"}', Direction.SERVER_TO_CLIENT)

    def test_extra_fields_ignored_and_text_dropped_outside_sentence(self) -> None:
        msg = decode('{"type":"tts","state":"start","text":"x","glyphs":[]}',
                     Direction.SERVER_TO_CLIENT)
        self.assertEqual(msg, Tts("", TtsState.START))

    def test_missing_session_id_is_empty(self) -> None:
        # upstream шлёт session_id="" до получения server hello
        self.assertEqual(decode('{"type":"stt","text":"a"}', Direction.SERVER_TO_CLIENT),
                         Stt("", "a"))


class StateMachineTest(unittest.TestCase):
    def test_manual_cycle(self) -> None:
        s = S.CONNECTING
        for event, expected in ((Event.CONNECTED, S.IDLE), (Event.LISTEN_START, S.LISTENING),
                                (Event.LISTEN_STOP, S.THINKING), (Event.TTS_START, S.SPEAKING),
                                (Event.TTS_STOP, S.IDLE)):
            s = transition(s, event)
            self.assertIs(s, expected)

    def test_auto_mode_resumes_listening(self) -> None:
        self.assertIs(transition(S.SPEAKING, Event.TTS_STOP, ListenMode.AUTO), S.LISTENING)

    def test_abort_from_active(self) -> None:
        for st in (S.LISTENING, S.THINKING, S.SPEAKING):
            self.assertIs(transition(st, Event.ABORT), S.IDLE)

    def test_disconnect_from_anywhere(self) -> None:
        for st in S:
            expected = S.STOPPING if st is S.STOPPING else S.OFFLINE
            self.assertIs(transition(st, Event.DISCONNECTED), expected)

    def test_late_messages_are_noop(self) -> None:
        self.assertIs(transition(S.IDLE, Event.TTS_STOP), S.IDLE)
        self.assertIs(transition(S.IDLE, Event.ABORT), S.IDLE)

    def test_invalid(self) -> None:
        for st, ev in ((S.IDLE, Event.LISTEN_STOP), (S.SPEAKING, Event.LISTEN_START),
                       (S.OFFLINE, Event.LISTEN_START), (S.IDLE, Event.CONNECTED),
                       (S.OFFLINE, Event.TTS_START)):
            with self.subTest(st=st, ev=ev), self.assertRaises(InvalidTransition):
                transition(st, ev)

    def test_shutdown_is_final(self) -> None:
        self.assertIs(transition(S.SPEAKING, Event.SHUTDOWN), S.STOPPING)
        for ev in Event:
            self.assertIs(transition(S.STOPPING, ev), S.STOPPING)

    def test_error_and_recover(self) -> None:
        self.assertIs(transition(S.THINKING, Event.ERROR), S.ERROR)
        self.assertIs(transition(S.ERROR, Event.RECOVER), S.IDLE)


class ScenarioTest(unittest.TestCase):
    def test_expected_states(self) -> None:
        for path in _files("scenarios"):
            sc = scenario.load(path)
            checked = 0
            for i, (step, state) in enumerate(scenario.walk(sc)):
                if step.expect is not None:
                    checked += 1
                    self.assertIs(state, step.expect, f"{path.name}: шаг {i} ({step.note})")
            self.assertGreater(checked, 0, path.name)

    def test_bad_step_rejected(self) -> None:
        for steps in ([{"client": {}, "server": {}}], [{"delay": 600}],
                      [{"server": {"type": "tts", "state": "pause"}}],
                      [{"audio": {"from": "both", "frames": 3}}]):
            with self.subTest(steps=steps), self.assertRaises(ValueError):
                scenario.parse({"steps": steps})


class McpTest(unittest.TestCase):
    def setUp(self) -> None:
        self.server = mcp.DeviceMcpServer()
        self.volume: list[int] = []
        self.server.register("self.get_device_status", lambda a: {"volume": 50})
        self.server.register("self.audio_speaker.set_volume",
                             lambda a: self.volume.append(a["volume"]) or True)
        self.server.register("self.screen.set_brightness", lambda a: True)

    def _pair(self, req: str, resp: str) -> None:
        request = json.loads((FIX / "messages" / f"{req}.json").read_text(encoding="utf-8"))
        expected = json.loads((FIX / "messages" / f"{resp}.json").read_text(encoding="utf-8"))
        self.assertEqual(self.server.handle(request["payload"]), expected["payload"])

    def test_golden_exchange(self) -> None:
        self._pair("s2c_mcp_initialize", "c2s_mcp_initialize_result")
        self._pair("s2c_mcp_tools_list", "c2s_mcp_tools_list_result")
        self._pair("s2c_mcp_tools_call", "c2s_mcp_tools_call_result")
        self._pair("s2c_mcp_tools_call_unknown", "c2s_mcp_tools_call_error")
        self.assertEqual(self.volume, [40])

    def test_only_whitelisted_tools(self) -> None:
        with self.assertRaises(ValueError):
            self.server.register("self.reboot", lambda a: True)

    def test_argument_validation(self) -> None:
        for args in ({"volume": 101}, {"volume": "50"}, {"volume": True}, {},
                     {"volume": 5, "cmd": "rm"}, [50]):
            with self.subTest(args=args):
                resp = self.server.handle(mcp.request(7, "tools/call", {
                    "name": "self.audio_speaker.set_volume", "arguments": args}))
                self.assertEqual(resp["error"]["code"], mcp.INVALID_PARAMS)
        self.assertEqual(self.volume, [])

    def test_unregistered_tool_not_listed(self) -> None:
        srv = mcp.DeviceMcpServer()
        srv.register("self.get_device_status", lambda a: {})
        names = [t["name"] for t in srv.handle(mcp.request(1, "tools/list"))["result"]["tools"]]
        self.assertEqual(names, ["self.get_device_status"])
        resp = srv.handle(mcp.request(2, "tools/call", {"name": "self.screen.set_brightness",
                                                         "arguments": {"brightness": 5}}))
        self.assertEqual(resp["error"]["code"], mcp.INVALID_PARAMS)

    def test_no_reply_cases(self) -> None:
        # уведомления и ответы — молча; некорректные — warning, без ответа (как upstream)
        for payload in (mcp.notification("notifications/state_changed", {"newState": "idle"}),
                        mcp.result(5, {})):
            with self.subTest(payload=payload), self.assertNoLogs("protocol.mcp"):
                self.assertIsNone(self.server.handle(payload))
        for payload in ({"jsonrpc": "1.0", "method": "tools/list", "id": 1},
                        {"jsonrpc": "2.0", "method": "tools/list", "id": "abc"},
                        {"jsonrpc": "2.0", "method": "tools/list", "params": [1], "id": 1}):
            with self.subTest(payload=payload), self.assertLogs("protocol.mcp", "WARNING"):
                self.assertIsNone(self.server.handle(payload))

    def test_unknown_method(self) -> None:
        resp = self.server.handle(mcp.request(9, "resources/list"))
        self.assertEqual(resp["error"]["code"], mcp.METHOD_NOT_FOUND)

    def test_tool_exception_is_internal_error(self) -> None:
        srv = mcp.DeviceMcpServer()
        srv.register("self.get_device_status", lambda a: 1 / 0)
        with self.assertLogs("protocol.mcp", level="ERROR"):
            resp = srv.handle(mcp.request(3, "tools/call", {"name": "self.get_device_status"}))
        self.assertEqual(resp["error"]["code"], mcp.INTERNAL_ERROR)

    def test_parse_rpc_responses(self) -> None:
        self.assertIsInstance(mcp.parse_rpc(mcp.error(1, -32601, "x")), mcp.RpcResponse)
        with self.assertRaises(ProtocolError):
            mcp.parse_rpc({"jsonrpc": "2.0", "id": 1, "result": 1, "error": {}})


if __name__ == "__main__":
    unittest.main()
