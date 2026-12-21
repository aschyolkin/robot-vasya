"""WSS на NAS. У камеры и голосового API разные права и ключи."""

import asyncio
import hmac
import json
import os
import ssl
from collections import deque
from http import HTTPStatus
from pathlib import Path

from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed


class _RecentFrames:
    """Только проверенные JPEG текущего соединения камеры, до 6 МиБ."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._camera: ServerConnection | None = None
        self._frames: deque[tuple[float, bytes]] = deque(maxlen=24)
        self._timer: asyncio.TimerHandle | None = None

    def disconnect(self, camera: ServerConnection) -> None:
        if camera is self._camera:
            self._camera = None
            self._frames.clear()
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None

    def _expire(self) -> None:
        self._timer = None
        now = self._loop.time()
        while self._frames and self._frames[0][0] + 2 <= now:
            self._frames.popleft()
        if self._frames:
            self._timer = self._loop.call_at(self._frames[0][0] + 2, self._expire)

    def add(self, camera: ServerConnection, received: float, jpeg: bytes) -> None:
        if self._camera is not None and camera is not self._camera:
            self.disconnect(self._camera)
        self._camera = camera
        self._frames.append((received, jpeg))
        if self._timer is None:
            self._expire()

    def nearest(self, lookback_ms: int) -> bytes | None:
        now = self._loop.time()
        if (self._camera is None or self._camera.close_code is not None
                or not self._frames or self._frames[-1][0] + 1.2 < now):
            return None
        target = now - lookback_ms / 1000
        valid = (item for item in self._frames if item[0] + 2 > now)
        return min(valid, key=lambda item: abs(item[0] - target))[1]


def service(host: str, port: int, key: str, detect, tls: ssl.SSLContext | None,
            *, query_key: str = "", source: str = "", analyze=None):
    if len(key) != 64 or not key.isascii():
        raise ValueError("vision key")
    lock = asyncio.Lock()
    if analyze and (len(query_key) != 64 or not query_key.isascii() or query_key == key or not source):
        raise ValueError("vision query configuration")
    waiting = None
    loop = asyncio.get_running_loop()
    recent = _RecentFrames(loop)

    def authorize(connection, request):
        if request.path == "/health/ready":
            return connection.respond(HTTPStatus.OK, "ok\n")
        if request.path == "/vision/v1/":
            secret = key
        elif request.path == "/query/v1/" and analyze:
            secret = query_key
        else:
            return connection.respond(HTTPStatus.NOT_FOUND, "Not found\n")
        values = request.headers.get_all("Authorization")
        if (len(values) != 1 or not values[0].isascii()
                or not hmac.compare_digest(values[0], "Bearer " + secret)):
            return connection.respond(HTTPStatus.UNAUTHORIZED, "Unauthorized\n")
        return None

    async def query(ws: ServerConnection) -> None:
        nonlocal waiting
        raw = await asyncio.wait_for(ws.recv(), 3)
        if not isinstance(raw, str) or len(raw) > 512:
            await ws.close(1003)
            return
        try:
            data = json.loads(raw)
            action, name = data["action"], data.get("name", "")
            if action not in ("identify", "enroll", "forget", "objects", "gesture", "describe"):
                raise ValueError
            if not isinstance(name, str) or len(name) > 60:
                raise ValueError
            lookback = None
            if action in ("objects", "gesture", "describe") and "lookback_ms" in data:
                lookback = data["lookback_ms"]
                if type(lookback) is not int or not 0 <= lookback <= 1800:
                    raise ValueError
        except (KeyError, ValueError, TypeError, RecursionError):
            await ws.close(1007)
            return
        frame = recent.nearest(lookback) if lookback is not None else None
        if action != "forget" and frame is None:
            if waiting is not None:
                await ws.send('{"status":"busy"}')
                return
            waiting = loop.create_future()
            closed = asyncio.create_task(ws.wait_closed())
            try:
                await asyncio.wait((waiting, closed), timeout=2.5, return_when=asyncio.FIRST_COMPLETED)
                if closed.done():
                    return
                if not waiting.done():
                    await ws.send('{"status":"offline"}')
                    return
                frame = waiting.result()
            finally:
                closed.cancel()
                waiting.cancel()
                waiting = None
        async with lock:
            if ws.close_code is not None:
                return
            result = await asyncio.to_thread(analyze, action, name, frame)
        await ws.send(result if action == "describe" and isinstance(result, bytes) else json.dumps(result))

    async def handle(ws: ServerConnection) -> None:
        try:
            if ws.request.path == "/query/v1/":
                await query(ws)
                return
            while True:
                frame = await asyncio.wait_for(ws.recv(), 8)
                if not isinstance(frame, bytes):
                    await ws.close(1003)
                    return
                received = loop.time()
                recipient = waiting
                try:
                    async with lock:
                        result = await asyncio.to_thread(detect, frame)
                except ValueError:
                    await ws.close(1007)
                    return
                if analyze and ws.remote_address[0] == source:
                    recent.add(ws, received, frame)
                    if recipient is not None and not recipient.done():
                        recipient.set_result(frame)
                del recipient
                del frame
                await ws.send(json.dumps(result))
        except (ConnectionClosed, TimeoutError):
            return
        finally:
            recent.disconnect(ws)

    return serve(handle, host, port, process_request=authorize, ssl=tls, compression=None,
                 max_size=256 * 1024, max_queue=1, open_timeout=5, close_timeout=1)


async def main() -> None:
    from .detector import Detector
    from .analysis import Analysis
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain("/keys/cert.pem", "/keys/key.pem")
    models = Path("/models")
    detector = Detector(models)
    analyze = Analysis(models, detector, Path("/data/gallery.json"))
    async with service("0.0.0.0", 8003, os.environ["VISION_KEY"], detector, tls,
                       query_key=Path("/control/key").read_text().strip(),
                       source=os.environ["VISION_SOURCE"], analyze=analyze) as server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
