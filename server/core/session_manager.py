"""Реестр сессий: одна активная голосовая сессия на device_id, устройства изолированы.

Новое подключение того же устройства вытесняет старое (старое закрывается с CLOSE_REPLACED,
его конвейер отменяется и повторно не выполняется).
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from .dialog_controller import DialogController

log = logging.getLogger(__name__)

CloseFn = Callable[[int, str], Awaitable[None]]


def new_session_id() -> str:
    return "s-" + secrets.token_hex(8)


@dataclass
class Session:
    device_id: str
    client_id: str
    session_id: str
    controller: DialogController
    close_ws: CloseFn
    started_at: float = field(default_factory=time.monotonic)


class SessionManager:
    def __init__(self, id_factory: Callable[[], str] = new_session_id) -> None:
        self._id_factory = id_factory
        self._by_device: dict[str, Session] = {}
        self._lock = asyncio.Lock()

    def new_id(self) -> str:
        return self._id_factory()

    async def register(self, session: Session, replaced_code: int) -> None:
        async with self._lock:
            old = self._by_device.get(session.device_id)
            self._by_device[session.device_id] = session
        if old is not None:
            log.info("устройство переподключилось: закрываю прежнюю сессию %s", old.session_id)
            await old.controller.close()
            try:
                await old.close_ws(replaced_code, "replaced by new connection")
            except Exception:  # noqa: BLE001 — старое соединение могло уже умереть
                log.debug("прежнее соединение уже закрыто")

    async def unregister(self, session: Session) -> None:
        async with self._lock:
            if self._by_device.get(session.device_id) is session:
                del self._by_device[session.device_id]
        await session.controller.close()

    def get(self, device_id: str) -> Session | None:
        return self._by_device.get(device_id)

    def sessions(self) -> list[Session]:
        return list(self._by_device.values())

    async def close_all(self, code: int) -> None:
        for s in self.sessions():
            await s.controller.close()
            try:
                await s.close_ws(code, "server shutdown")
            except Exception:  # noqa: BLE001
                pass
        self._by_device.clear()
