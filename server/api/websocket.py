"""WS /xiaozhi/v1/ — подключение устройства по поднабору XiaoZhi WebSocket v1.

Порядок: заголовки (до accept) -> accept -> client hello за hello_timeout_s (binary до hello —
ошибка протокола) -> server hello -> цикл кадров в DialogController. При любом выходе —
очистка сессии (отмена задач, буферы, Opus).
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import WebSocket
from starlette.responses import PlainTextResponse
from starlette.websockets import WebSocketDisconnect, WebSocketState

from protocol import MAX_JSON_BYTES, encode

from ..core.dialog_controller import DialogController, SessionClose
from ..core.session_manager import Session
from ..services.vision import VisionClient
from ..protocol.xiaozhi_v1 import (CLOSE_HELLO_TIMEOUT, CLOSE_INTERNAL, CLOSE_NORMAL,
                                   CLOSE_PROTOCOL_ERROR, CLOSE_REPLACED, CLOSE_TOO_BIG,
                                   HandshakeError, check_headers, parse_client_hello,
                                   server_hello)

log = logging.getLogger(__name__)


async def _deny(ws: WebSocket, err: HandshakeError) -> None:
    log.warning("отказ в подключении: %s", err.reason)
    try:  # HTTP-ответ до апгрейда (401/400/503), если сервер это поддерживает
        await ws.send_denial_response(PlainTextResponse(err.reason + "\n", err.http_status))
    except RuntimeError:
        await ws.close(code=1008)


async def device_endpoint(ws: WebSocket) -> None:
    st = ws.app.state.vasya
    try:
        dev = check_headers(ws.headers, st.settings.auth_token.get_secret_value())
    except HandshakeError as err:
        await _deny(ws, err)
        return
    await ws.accept()
    send_lock = asyncio.Lock()

    async def send_text(text: str) -> None:
        async with send_lock:
            await ws.send_text(text)

    async def send_bytes(data: bytes) -> None:
        async with send_lock:
            await ws.send_bytes(data)

    async def close_ws(code: int, reason: str) -> None:
        if ws.application_state is not WebSocketState.DISCONNECTED:
            await ws.close(code=code, reason=reason)

    session: Session | None = None
    try:
        try:
            first = await asyncio.wait_for(ws.receive(), st.settings.hello_timeout_s)
        except asyncio.TimeoutError:
            await close_ws(CLOSE_HELLO_TIMEOUT, "hello timeout")
            return
        if first["type"] == "websocket.disconnect":
            return
        if first.get("text") is None:
            raise HandshakeError("binary frame до hello")
        hello = parse_client_hello(first["text"])
        sid = st.sessions.new_id()
        vision = None
        if (st.settings.vision_url and st.settings.vision_source
                and ws.client and ws.client.host == st.settings.vision_source):
            describe = getattr(st.providers.llm, "describe", None) if st.settings.vision_cloud else None
            vision = VisionClient(st.settings.vision_url, describe)
        controller = DialogController(sid, hello, st.providers, st.settings, send_text, send_bytes,
                                      vision=vision,
                                      tools=st.tools, server_info=st.server_info,
                                      device_id=dev.device_id, client_id=dev.client_id,
                                      store=st.store, redact_secrets=st.secrets,
                                      vad_factory=st.vad_factory, speaker=st.speaker)
        session = Session(dev.device_id, dev.client_id, sid, controller, close_ws)
        await st.sessions.register(session, CLOSE_REPLACED)
        await send_text(encode(server_hello(sid, hello)))
        log.info("сессия %s открыта (кадр %d мс, mcp %s)", sid, controller.frame_ms,
                 "да" if controller.device else "нет")
        controller.start()
        await _loop(ws, controller)
    except HandshakeError as err:
        log.warning("рукопожатие: %s", err.reason)
        await close_ws(err.close_code, err.reason[:120])
    except SessionClose as exc:
        log.warning("сессия %s закрыта: %s", session.session_id if session else "-", exc.reason)
        await close_ws(exc.code, exc.reason)
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001
        log.exception("сессия %s: внутренняя ошибка", session.session_id if session else "-")
        await close_ws(CLOSE_INTERNAL, "internal error")
    finally:
        if session is not None:
            await st.sessions.unregister(session)
            log.info("сессия %s закрыта, статистика %s", session.session_id,
                     session.controller.stats)


async def _loop(ws: WebSocket, controller: DialogController) -> None:
    while True:
        msg = await ws.receive()
        if msg["type"] == "websocket.disconnect":
            return
        text, data = msg.get("text"), msg.get("bytes")
        if text is not None:
            if len(text) > MAX_JSON_BYTES:
                raise SessionClose(CLOSE_TOO_BIG, "text frame too large")
            await controller.handle_text(text)
        elif data is not None:
            controller.handle_audio(data)
        else:
            raise SessionClose(CLOSE_PROTOCOL_ERROR, "empty frame")


__all__ = ["device_endpoint", "CLOSE_NORMAL"]
