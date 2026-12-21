"""Локальный симулятор протокола по сценариям (tests/fixtures/protocol/scenarios).

Две роли, один формат сценария:

* server — притворяется сервером «Васи»: проверяет заголовки, ждёт от клиента шаги `client`,
  шлёт шаги `server`/`raw`/`audio`, рвёт соединение на `disconnect`. Для тестов клиента S905.
* client — притворяется приставкой: шлёт шаги `client`, проверяет, что сервер прислал шаги
  `server`. Для smoke-теста нашего FastAPI-сервера (server/01).

Аудио — фиктивные Opus-пакеты (настоящего кодека здесь нет). Зависимость — `websockets` (>=13),
поэтому модуль не импортируется из protocol/__init__.

    python -m protocol.simulator server tests/fixtures/protocol/scenarios/full_cycle.json
    python -m protocol.simulator client ws://127.0.0.1:8765/ws scenario.json --token test
"""

from __future__ import annotations

import argparse
import asyncio
import http
import json
import logging
import re
import sys
from dataclasses import dataclass, field
from typing import Any, Callable

from websockets.asyncio.client import ClientConnection, connect
from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.exceptions import ConnectionClosed, WebSocketException

from . import scenario as sc
from .audio import DEFAULT_FRAME_MS, MAX_OPUS_PACKET_BYTES, PROTOCOL_VERSION
from .codec import MAX_JSON_BYTES, ProtocolError, decode, encode
from .mcp import DEVICE_TOOLS, DeviceMcpServer
from .messages import Direction, Listen, ListenState

log = logging.getLogger(__name__)

# Короткий валидный Opus-пакет (TOC 0xF8: CELT 20 мс, моно) — заглушка вместо речи.
FAKE_OPUS_PACKET = b"\xf8\xff\xfe"
ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,64}")
MAX_FRAME_BYTES = max(MAX_JSON_BYTES, MAX_OPUS_PACKET_BYTES)


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    steps_done: int = 0
    audio_received: int = 0
    connections: int = 0

    @property
    def ok(self) -> bool:
        return not self.errors

    def fail(self, text: str) -> None:
        log.error("симулятор: %s", text)
        self.errors.append(text)


class _Inbox:
    """Входящие кадры одного соединения: текст — в очередь, бинарные — в счётчик."""

    def __init__(self, ws: ServerConnection | ClientConnection, report: Report,
                 audio_allowed: Callable[[], bool] | None = None,
                 on_text: Callable[[str], None] | None = None) -> None:
        self.ws = ws
        self.report = report
        self.audio_allowed = audio_allowed
        self.on_text = on_text
        self.texts: asyncio.Queue[str] = asyncio.Queue(maxsize=256)
        self.closed = asyncio.Event()
        self.audio_changed = asyncio.Event()
        self.task = asyncio.create_task(self._pump())

    async def _pump(self) -> None:
        try:
            async for frame in self.ws:
                if isinstance(frame, bytes):
                    if len(frame) > MAX_OPUS_PACKET_BYTES:
                        self.report.fail(f"Opus-пакет {len(frame)} байт > {MAX_OPUS_PACKET_BYTES}")
                    if self.audio_allowed is not None and not self.audio_allowed():
                        self.report.fail("аудио от клиента вне LISTENING")
                    self.report.audio_received += 1
                    self.audio_changed.set()
                else:
                    if self.on_text is not None:
                        self.on_text(frame)  # до очереди: аудио может прийти сразу следом
                    await self.texts.put(frame)
        except ConnectionClosed:
            pass
        finally:
            self.closed.set()
            self.audio_changed.set()

    async def next_text(self, timeout: float) -> str | None:
        get = asyncio.ensure_future(self.texts.get())
        closed = asyncio.ensure_future(self.closed.wait())
        done, _ = await asyncio.wait({get, closed}, timeout=timeout,
                                     return_when=asyncio.FIRST_COMPLETED)
        closed.cancel()
        if get in done:
            return get.result()
        get.cancel()
        return None

    async def wait_audio(self, total: int, timeout: float) -> bool:
        async def _wait() -> None:
            while self.report.audio_received < total and not self.closed.is_set():
                self.audio_changed.clear()
                await self.audio_changed.wait()
        try:
            await asyncio.wait_for(_wait(), timeout)
        except asyncio.TimeoutError:
            return False
        return self.report.audio_received >= total


async def _send_audio(ws: Any, frames: int, time_scale: float) -> None:
    for _ in range(frames):
        await ws.send(FAKE_OPUS_PACKET)
        if time_scale:
            await asyncio.sleep(DEFAULT_FRAME_MS / 1000 * time_scale)


# --- роль: сервер -------------------------------------------------------------------------

class ScenarioServer:
    """Сервер по сценарию. Курсор сценария переживает переподключения клиента."""

    def __init__(self, scenario: sc.Scenario, *, token: str = "test", time_scale: float = 1.0,
                 step_timeout: float = 15.0) -> None:
        self.scenario = scenario
        self.token = token
        self.time_scale = time_scale
        self.step_timeout = step_timeout
        self.report = Report()
        self.done = asyncio.Event()
        self._cursor = 0
        self._audio_expected = 0
        self._listening = False

    def process_request(self, connection: ServerConnection, request: Any) -> Any:
        h = request.headers
        if h.get("Authorization") != f"Bearer {self.token}":
            return connection.respond(http.HTTPStatus.UNAUTHORIZED, "bad token\n")
        if h.get("Protocol-Version") != str(PROTOCOL_VERSION):
            return connection.respond(http.HTTPStatus.BAD_REQUEST, "bad Protocol-Version\n")
        for name in ("Device-Id", "Client-Id"):
            if not ID_RE.fullmatch(h.get(name, "")):
                return connection.respond(http.HTTPStatus.BAD_REQUEST, f"bad {name}\n")
        return None

    async def handler(self, ws: ServerConnection) -> None:
        if self.done.is_set():
            await ws.close(1013, "scenario finished")
            return
        self.report.connections += 1
        inbox = _Inbox(ws, self.report, audio_allowed=lambda: self._listening,
                       on_text=self._track_listening)
        try:
            await self._run(ws, inbox)
        finally:
            inbox.task.cancel()

    async def _run(self, ws: ServerConnection, inbox: _Inbox) -> None:
        steps = self.scenario.steps
        while self._cursor < len(steps):
            step = steps[self._cursor]
            if step.delay and self.time_scale:
                await asyncio.sleep(step.delay * self.time_scale)
            self._cursor += 1
            self.report.steps_done += 1
            where = f"шаг {self._cursor - 1}"
            if step.kind == "client":
                if not await self._expect_client(inbox, step, where):
                    await ws.close(1002, "unexpected message")
                    self.done.set()
                    return
            elif step.kind == "server":
                await ws.send(encode(step.message))
            elif step.kind == "raw":
                await ws.send(step.raw)
            elif step.kind == "audio" and step.audio_from == "server":
                await _send_audio(ws, step.frames, self.time_scale)
            elif step.kind == "audio":
                self._audio_expected += step.frames
                if not await inbox.wait_audio(self._audio_expected, self.step_timeout):
                    self.report.fail(f"{where}: получено {self.report.audio_received} аудиокадров "
                                     f"из {self._audio_expected}")
            elif step.kind == "disconnect":
                self._listening = False
                await ws.close(1001, "scenario disconnect")
                return  # следующий шаг выполнит новое соединение
            # event/wait — локальные для клиента: только пауза
        await ws.close(1000, "scenario done")
        self.done.set()

    async def _expect_client(self, inbox: _Inbox, step: sc.Step, where: str) -> bool:
        text = await inbox.next_text(self.step_timeout)
        if text is None:
            self.report.fail(f"{where}: клиент не прислал {step.message.type}")
            return False
        try:
            got = decode(text, Direction.CLIENT_TO_SERVER)
        except ProtocolError as exc:
            self.report.fail(f"{where}: {exc}")
            return False
        if got.to_dict() != step.message.to_dict():
            self.report.fail(f"{where}: ждали {step.message.to_dict()}, получили {got.to_dict()}")
            return False
        return True

    def _track_listening(self, text: str) -> None:
        try:
            msg = decode(text, Direction.CLIENT_TO_SERVER)
        except ProtocolError:
            return  # ошибку зафиксирует _expect_client
        if isinstance(msg, Listen):
            self._listening = msg.state is ListenState.START
        elif msg.type == "abort":
            self._listening = False

    async def start(self, host: str = "127.0.0.1", port: int = 0) -> Server:
        return await serve(self.handler, host, port, process_request=self.process_request,
                           max_size=MAX_FRAME_BYTES, compression=None)


# --- роль: клиент -------------------------------------------------------------------------

async def run_client(url: str, scenario: sc.Scenario, *, token: str = "test",
                     device_id: str = "sim-device", client_id: str = "sim-client",
                     time_scale: float = 1.0, step_timeout: float = 15.0) -> Report:
    """Пройти сценарий за приставку против сервера по адресу url.

    Как настоящая приставка, берёт session_id из server hello: в исходящих сообщениях
    session_id сценария заменяется им, во входящих — сравнивается с ним (значение в сценарии —
    только образец).
    """
    report = Report()
    actual_sid: str | None = None
    # Как настоящая приставка: на MCP-запросы сервера, которых нет в сценарии (initialize/tools/list
    # сразу после hello), отвечает встроенный MCP-сервер устройства с фиктивными инструментами.
    mcp_device = DeviceMcpServer()
    for _name in DEVICE_TOOLS:
        mcp_device.register(_name, lambda args: True)

    async def answer_mcp(text: str) -> bool:
        """True — это был внесценарный MCP-запрос, ответ отправлен."""
        try:
            d = json.loads(text)
        except ValueError:
            return False
        if not isinstance(d, dict) or d.get("type") != "mcp" or not isinstance(d.get("payload"), dict):
            return False
        reply = mcp_device.handle(d["payload"])
        if reply is not None:
            await ws.send(json.dumps({"session_id": actual_sid, "type": "mcp", "payload": reply},
                                     ensure_ascii=False, separators=(",", ":")))
        return True

    def with_sid(d: dict[str, Any], sid: str | None) -> dict[str, Any]:
        return dict(d, session_id=sid) if sid is not None and "session_id" in d else d
    headers = {"Authorization": f"Bearer {token}", "Protocol-Version": str(PROTOCOL_VERSION),
               "Device-Id": device_id, "Client-Id": client_id}
    ws: ClientConnection | None = None
    inbox: _Inbox | None = None
    audio_expected = 0

    async def open_ws() -> None:
        nonlocal ws, inbox
        ws = await connect(url, additional_headers=headers, max_size=MAX_FRAME_BYTES,
                           compression=None, open_timeout=step_timeout)
        inbox = _Inbox(ws, report)
        report.connections += 1

    try:
        await open_ws()
        for i, step in enumerate(scenario.steps):
            if step.delay and time_scale:
                await asyncio.sleep(step.delay * time_scale)
            report.steps_done += 1
            if step.kind == "event" and step.event is sc.Event.CONNECT and inbox.closed.is_set():
                await open_ws()
            elif step.kind == "client":
                d = with_sid(step.message.to_dict(), actual_sid)
                await ws.send(json.dumps(d, ensure_ascii=False, separators=(",", ":")))
            elif step.kind == "audio" and step.audio_from == "client":
                await _send_audio(ws, step.frames, time_scale)
            elif step.kind == "audio":
                audio_expected += step.frames
                if not await inbox.wait_audio(audio_expected, step_timeout):
                    report.fail(f"шаг {i}: получено {report.audio_received} аудиокадров "
                                f"из {audio_expected}")
            elif step.kind in ("server", "raw"):
                text = await inbox.next_text(step_timeout)
                expected = encode(step.message) if step.kind == "server" else step.raw
                while (text is not None and step.kind == "server" and step.message.type != "mcp"
                       and await answer_mcp(text)):
                    text = await inbox.next_text(step_timeout)
                if text is None:
                    report.fail(f"шаг {i}: сервер не прислал ожидаемое сообщение")
                    break
                if step.kind == "raw":
                    if text != expected:
                        report.fail(f"шаг {i}: ждали raw {expected!r}, получили {text!r}")
                    continue
                try:
                    got = decode(text, Direction.SERVER_TO_CLIENT).to_dict()
                except ProtocolError as exc:
                    report.fail(f"шаг {i}: {exc}")
                    continue
                if got.get("type") == "hello" and "session_id" in got:
                    actual_sid = got["session_id"]
                want = with_sid(step.message.to_dict(), actual_sid)
                if got != want:
                    report.fail(f"шаг {i}: ждали {want}, получили {got}")
            elif step.kind == "disconnect":
                await asyncio.wait_for(inbox.closed.wait(), step_timeout)
            elif step.kind == "event" and step.event is sc.Event.DISCONNECTED:
                await ws.close()
    except (OSError, WebSocketException, asyncio.TimeoutError) as exc:
        report.fail(f"соединение: {exc.__class__.__name__}: {exc}")
    finally:
        if ws is not None:
            await ws.close()
    return report


# --- CLI ----------------------------------------------------------------------------------

async def _main_server(args: argparse.Namespace) -> int:
    srv = ScenarioServer(sc.load(args.scenario), token=args.token, time_scale=args.time_scale)
    async with await srv.start(args.host, args.port) as server:
        port = server.sockets[0].getsockname()[1]
        log.info("симулятор-сервер: ws://%s:%d (сценарий %s)", args.host, port,
                 srv.scenario.name)
        await srv.done.wait()
    log.info("готово: шагов %d, соединений %d, аудио от клиента %d, ошибок %d",
             srv.report.steps_done, srv.report.connections, srv.report.audio_received,
             len(srv.report.errors))
    return 0 if srv.report.ok else 1


async def _main_client(args: argparse.Namespace) -> int:
    rep = await run_client(args.url, sc.load(args.scenario), token=args.token,
                           time_scale=args.time_scale)
    log.info("готово: шагов %d, соединений %d, аудио от сервера %d, ошибок %d",
             rep.steps_done, rep.connections, rep.audio_received, len(rep.errors))
    return 0 if rep.ok else 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m protocol.simulator", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="role", required=True)
    ps = sub.add_parser("server", help="сервер по сценарию (для тестов клиента)")
    ps.add_argument("scenario")
    ps.add_argument("--host", default="127.0.0.1")
    ps.add_argument("--port", type=int, default=8765)
    pc = sub.add_parser("client", help="клиент по сценарию (для smoke-теста сервера)")
    pc.add_argument("url")
    pc.add_argument("scenario")
    for sp in (ps, pc):
        # Токен симулятора — тестовый, не секрет. Настоящий токен — только из env/secrets.
        sp.add_argument("--token", default="test")
        sp.add_argument("--time-scale", type=float, default=1.0,
                        help="множитель пауз: 0 — без пауз, 0.1 — в 10 раз быстрее")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    coro = _main_server(args) if args.role == "server" else _main_client(args)
    try:
        return asyncio.run(coro)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
