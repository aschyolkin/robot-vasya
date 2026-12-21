"""Доступ голосовой сессии к отдельному сервису зрения."""

import asyncio
import json
import logging
import ssl
from collections.abc import Awaitable, Callable
from pathlib import Path

from websockets.asyncio.client import connect

log = logging.getLogger(__name__)
OFFLINE = "Не получил кадр с камеры. Попробуй ещё раз."
ANSWERS = {
    "offline": OFFLINE,
    "busy": "Камера занята. Попробуй ещё раз.",
    "no_face": "Не вижу лица. Посмотри прямо в камеру.",
    "small_face": "Подойди поближе к камере.",
    "many_faces": "Вижу несколько лиц. Останься в кадре один.",
    "invalid_name": "Не разобрал имя.",
    "exists": "Это имя уже занято. Сначала попроси меня забыть прежнее лицо.",
    "enrolled": "Запомнил твоё лицо.",
    "forgotten": "Удалил запись лица.",
    "missing": "У меня нет лица с таким именем.",
}
POSES = {
    "raised": "Вижу поднятую руку. Вторую не могу разглядеть.",
    "one_hand": "Вижу одну поднятую руку.",
    "both_hands": "Вижу обе поднятые руки.",
    "none": "Поднятых рук не вижу.",
    "unknown": "Не могу разобрать жест. Отойди так, чтобы в кадре были плечи и руки.",
}


def local_answer(result: dict) -> str:
    status = result["status"]
    if status == "objects":
        labels = result["labels"]
        return "В кадре " + ", ".join(labels) + "." if labels else "Не удалось различить предметы."
    if status == "gesture":
        return POSES[result["pose"]]
    if status == "identity":
        return f"Кажется, это {result['name']}." if result["name"] else "Я пока не узнаю это лицо."
    return ANSWERS[status]


class VisionClient:
    def __init__(self, url: str, describe: Callable[[str, bytes], Awaitable[str]] | None,
                 control: Path = Path("/vision-control")) -> None:
        self.url = url
        self.control = control
        self.describe = describe
        self.stats: dict[str, int] = {}
        self.described = False

    def _count(self, event: str) -> None:
        key = "vision_" + event
        self.stats[key] = self.stats.get(key, 0) + 1

    async def _request(self, action: str, argument: str, *, lookback_ms: int | None = None) -> str | bytes:
        if not self.url.startswith("wss://"):
            raise ValueError("vision TLS")
        tls = ssl.create_default_context(cafile=str(self.control / "cert.pem"))
        key = (self.control / "key").read_text().strip()
        body = {"action": action}
        if lookback_ms is not None and action in ("describe", "gesture", "objects"):
            body["lookback_ms"] = lookback_ms
        if action in ("enroll", "forget"):
            body["name"] = argument
        async with connect(self.url, ssl=tls, proxy=None, compression=None, max_size=256 * 1024,
                           open_timeout=2, close_timeout=1,
                           additional_headers={"Authorization": "Bearer " + key}) as ws:
            await ws.send(json.dumps(body))
            return await ws.recv()

    async def ask(self, action: str, argument: str, *, lookback_ms: int | None = None) -> str:
        self.described = False
        self._count(action)
        if action == "describe" and not self.describe:
            self._count("disabled")
            return "Описание кадра через облако выключено."
        try:
            async with asyncio.timeout(6):
                if lookback_ms is not None and action in ("describe", "gesture", "objects"):
                    response = await self._request(action, argument, lookback_ms=lookback_ms)
                else:
                    response = await self._request("objects" if action == "check" else action, argument)
            if isinstance(response, str):
                result = json.loads(response)
                if action == "check" and result["status"] == "objects":
                    return "Камера работает, свежий кадр получен. Можешь спросить, что я вижу."
                answer = local_answer(result)
                if result["status"] in ("offline", "busy", "no_face", "small_face", "many_faces"):
                    self._count(result["status"])
                if result.get("pose") == "unknown":
                    self._count("gesture_unclear")
                if result.get("labels") == []:
                    self._count("objects_empty")
                return answer
            if action != "describe" or not response.startswith(b"\xff\xd8"):
                raise ValueError("unexpected response")
        except Exception as exc:
            self._count("service_error")
            log.warning("Зрение недоступно (%s)", type(exc).__name__)
            if action in ("enroll", "forget"):
                return "Не удалось проверить, сохранилось ли изменение."
            return OFFLINE
        try:
            async with asyncio.timeout(12):
                answer = await self.describe(argument, response)
                self._count("cloud_ok")
                self.described = True
                return answer
        except asyncio.CancelledError:
            self._count("cloud_cancelled")
            raise
        except Exception as exc:
            self._count("cloud_error")
            log.warning("Описание кадра недоступно (%s)", type(exc).__name__)
            return "Получил кадр, но не смог его описать."
