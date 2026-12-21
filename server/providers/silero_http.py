"""TTS-провайдер API: нормализация текста + HTTP к TTS-сервису (server/tts_service, отдельный контейнер).

Текст -> разметка интонации (services/speech_markup: [пауза], {+…}, {-…}, {>…}) -> по сегментам
normalize_for_tts (цифры, латиница) -> apply_lexicon (поправки произношения Silero)
-> POST {url}/v1/synthesize -> PCM int16 mono 24 кГц. Адрес сервиса фиксирован настройками,
ответ проверяется (частота, формат, размер).
"""

from __future__ import annotations

import httpx

from protocol.audio import DOWNLINK_SAMPLE_RATE

from ..services.speech_markup import mark_questions, parse
from ..services.text_norm import normalize_for_tts
from ..services.tts_lexicon import apply_lexicon

MAX_AUDIO_S = 60          # предложение длиннее минуты звука — ошибка, а не поток в память


class SileroHttpTts:
    name = "silero"
    sample_rate = DOWNLINK_SAMPLE_RATE

    def __init__(self, url: str, timeout_s: float = 30.0, max_chars: int = 600,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.url = url.rstrip("/")
        self.max_chars = max_chars
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(timeout_s, connect=3.0),
                                         transport=transport, follow_redirects=False)

    @staticmethod
    def prepare(text: str) -> str:
        return apply_lexicon(normalize_for_tts(text))

    def request_body(self, text: str) -> dict | None:
        """Тело запроса к TTS-сервису: простой текст или сегменты с интонацией. None — нечего говорить."""
        # У VITS собственная нормализация и словари на стороне TTS-сервиса.
        prepare = str.strip if self.name == "gigaedge" else self.prepare
        segments = mark_questions(parse(text))
        if all(not s.break_ms and not s.pitch_step and not s.rate for s in segments):
            prepared = prepare(" ".join(s.text for s in segments))[: self.max_chars]
            return {"text": prepared} if prepared else None
        out, total = [], 0
        for s in segments:
            if s.break_ms:
                out.append({"break_ms": s.break_ms})
                continue
            prepared = prepare(s.text)[: max(0, self.max_chars - total - int(bool(total)))]
            if prepared:
                total += len(prepared) + int(bool(total))
                out.append({"text": prepared, "pitch_step": s.pitch_step, "rate": s.rate})
        return {"segments": out} if total else None

    async def synthesize(self, text: str) -> bytes:
        body = self.request_body(text)
        if body is None:
            return b""
        resp = await self._client.post(f"{self.url}/v1/synthesize", json=body)
        if resp.status_code != 200:
            raise RuntimeError(f"TTS-сервис: HTTP {resp.status_code}")
        if resp.headers.get("content-type", "").split(";")[0] != "audio/L16" \
                or resp.headers.get("x-sample-rate") != str(self.sample_rate):
            raise RuntimeError("TTS-сервис: неожиданный формат ответа")
        pcm = resp.content
        if len(pcm) % 2 or len(pcm) > MAX_AUDIO_S * self.sample_rate * 2:
            raise RuntimeError("TTS-сервис: неверный размер аудио")
        return pcm

    async def ready(self) -> bool:
        try:
            resp = await self._client.get(f"{self.url}/health/ready", timeout=3.0)
        except httpx.HTTPError:
            return False
        return resp.status_code == 200

    async def close(self) -> None:
        await self._client.aclose()
