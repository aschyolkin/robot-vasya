"""Клиент n8n (ТЗ server/07): вызов фиксированных webhook-флоу по единому контракту.

* Базовый URL и пути — только из настроек и таблицы инструментов сервера; от LLM приходит лишь имя
  инструмента и аргументы, проверенные реестром по схеме.
* Аутентификация — `Authorization: Bearer <VASYA_N8N_TOKEN>` (в n8n — Header Auth credential).
* Запрос: {"request_id", "tool", "arguments"}; ответ: {"request_id", "ok", "data", "error": {code, message}}
  — проверяется схемой, request_id должен совпасть.
* Таймаут на каждый вызов; повтор (один, с тем же request_id и Idempotency-Key) — только для
  идемпотентных инструментов и только при сетевой ошибке/таймауте/5xx.
* В лог — инструмент, request_id, код; без токена, аргументов и данных ответа.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from typing import Any

import httpx
from pydantic import BaseModel, ValidationError

log = logging.getLogger(__name__)

PATH_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
CODE_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")
MAX_RESPONSE_BYTES = 64 * 1024
RETRY_STATUS = {500, 502, 503, 504}


class N8nError(Exception):
    """Нормализованная ошибка вызова: код + короткий текст для LLM (без деталей ответа)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


class _ErrorBody(BaseModel):
    code: str
    message: str = ""


class _Response(BaseModel):
    request_id: str
    ok: bool
    data: dict[str, Any] | None = None
    error: _ErrorBody | None = None


@dataclass(frozen=True)
class N8nResult:
    request_id: str
    data: dict[str, Any]


class N8nClient:
    def __init__(self, base_url: str, token: str, *, timeout_s: float = 8.0,
                 transport: httpx.AsyncBaseTransport | None = None,
                 retry_delay_s: float = 0.5) -> None:
        if not base_url.startswith(("http://", "https://")):
            raise SystemExit("VASYA_N8N_URL: нужен http(s) URL")
        if not token:
            raise SystemExit("VASYA_N8N_TOKEN не задан")
        self.base_url = base_url.rstrip("/")
        self.retry_delay_s = retry_delay_s
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_s, connect=3.0), transport=transport,
            follow_redirects=False,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        self.calls = {"ok": 0, "error": 0}

    async def execute(self, path: str, tool: str, arguments: dict[str, Any], request_id: str, *,
                      idempotent: bool) -> N8nResult:
        """Вызвать флоу по фиксированному пути. N8nError — с нормализованным кодом."""
        if not PATH_RE.fullmatch(path):
            raise ValueError(f"недопустимый путь webhook {path!r}")      # ошибка таблицы, не LLM
        body = {"request_id": request_id, "tool": tool, "arguments": arguments}
        attempts = 2 if idempotent else 1
        for attempt in range(1, attempts + 1):
            try:
                result = await self._once(path, body, request_id)
            except _Retryable as exc:
                log.warning("n8n %s %s: %s (попытка %d)", tool, request_id, exc.code, attempt)
                if attempt == attempts:
                    self.calls["error"] += 1
                    raise N8nError(exc.code, exc.message) from None
                await asyncio.sleep(self.retry_delay_s)
                continue
            except N8nError as exc:
                self.calls["error"] += 1
                log.warning("n8n %s %s: %s", tool, request_id, exc.code)
                raise
            self.calls["ok"] += 1
            return result
        raise N8nError("internal", "недостижимо")

    async def _once(self, path: str, body: dict[str, Any], request_id: str) -> N8nResult:
        try:
            resp = await self._client.post(f"{self.base_url}/webhook/{path}", json=body,
                                           headers={"Idempotency-Key": request_id})
        except httpx.TimeoutException:
            raise _Retryable("timeout", "Сервис автоматизаций не ответил вовремя") from None
        except httpx.TransportError:
            raise _Retryable("service_unavailable", "Сервис автоматизаций недоступен") from None
        if resp.status_code in (401, 403):
            raise N8nError("auth_failed", "Сервис автоматизаций отказал в доступе")
        if resp.status_code == 404:
            raise N8nError("workflow_not_found", "Сценарий автоматизации не найден или выключен")
        if resp.status_code in RETRY_STATUS and not _looks_like_contract(resp):
            raise _Retryable("service_unavailable", "Сервис автоматизаций временно недоступен")
        if len(resp.content) > MAX_RESPONSE_BYTES:
            raise N8nError("bad_response", "Слишком большой ответ сервиса автоматизаций")
        try:
            parsed = _Response.model_validate_json(resp.content)
        except ValidationError:
            raise N8nError("bad_response", "Сервис автоматизаций ответил не по контракту") from None
        if parsed.request_id != request_id:
            raise N8nError("bad_response", "Ответ относится к другому запросу")
        if not parsed.ok:
            err = parsed.error or _ErrorBody(code="workflow_error")
            code = err.code if CODE_RE.fullmatch(err.code) else "workflow_error"
            message = err.message[:200] or "Сценарий автоматизации завершился с ошибкой"
            raise N8nError(code, message)
        if parsed.data is None:
            raise N8nError("bad_response", "Сервис автоматизаций не вернул данные")
        return N8nResult(request_id, parsed.data)

    async def close(self) -> None:
        await self._client.aclose()


class _Retryable(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


def _looks_like_contract(resp: httpx.Response) -> bool:
    """5xx с телом по контракту — это ответ флоу (ошибка внешнего сервиса), а не сбой n8n."""
    try:
        _Response.model_validate_json(resp.content)
    except ValidationError:
        return False
    return True
