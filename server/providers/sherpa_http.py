"""ASR-провайдер API: HTTP к ASR-сервису (server/asr_service, отдельный контейнер).

PCM int16 mono 16 кГц -> POST {url}/v1/transcribe -> текст. Адрес сервиса фиксирован настройками,
ответ проверяется (JSON, тип и длина текста). Аудио и текст в лог не пишутся.
"""

from __future__ import annotations

import httpx

from protocol.audio import UPLINK_SAMPLE_RATE

from ..services.asr_fixes import fix_asr_text

MAX_TEXT_CHARS = 2000


class AsrError(RuntimeError):
    """Ошибка ASR-сервиса: unavailable | timeout | invalid_audio | model_error (без подробностей ответа)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class SherpaHttpAsr:
    name = "sherpa"

    def __init__(self, url: str, timeout_s: float = 30.0,
                 transport: httpx.AsyncBaseTransport | None = None, *, apply_fixes: bool = True,
                 provider: str = "sherpa") -> None:
        self.name = provider
        self.url = url.rstrip("/")
        self.model_id = ""
        self.apply_fixes = apply_fixes
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(timeout_s, connect=3.0),
                                         transport=transport, follow_redirects=False)

    async def transcribe(self, pcm: bytes, sample_rate: int) -> str:
        if sample_rate != UPLINK_SAMPLE_RATE:
            raise AsrError("invalid_audio")
        if not pcm:
            return ""
        try:
            resp = await self._client.post(f"{self.url}/v1/transcribe", content=pcm,
                                           headers={"Content-Type": "application/octet-stream",
                                                    "X-Sample-Rate": str(sample_rate)})
        except httpx.TimeoutException:
            raise AsrError("timeout") from None
        except httpx.HTTPError:
            raise AsrError("unavailable") from None
        if resp.status_code in (413, 422):
            raise AsrError("invalid_audio")
        if resp.status_code != 200:
            raise AsrError("unavailable" if resp.status_code == 503 else "model_error")
        try:
            data = resp.json()
            text = data["text"]
            if self.name != "sherpa" and data.get("provider") != self.name:
                raise AsrError("model_error")
        except (ValueError, KeyError, TypeError):
            raise AsrError("model_error") from None
        if not isinstance(text, str):
            raise AsrError("model_error")
        self.model_id = str(data.get("model_id", ""))[:64]
        text = text.strip()
        return (fix_asr_text(text) if self.apply_fixes else text)[:MAX_TEXT_CHARS]

    async def ready(self) -> bool:
        try:
            resp = await self._client.get(f"{self.url}/health/ready", timeout=3.0)
        except httpx.HTTPError:
            return False
        if resp.status_code != 200 or self.name == "sherpa":
            return resp.status_code == 200
        try:
            data = resp.json()
        except ValueError:
            return False
        return isinstance(data, dict) and data.get("provider") == self.name

    async def close(self) -> None:
        await self._client.aclose()
