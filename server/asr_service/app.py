"""ASR-сервис Васи. Одна завершённая фраза за запрос.

    POST /v1/transcribe  тело — PCM int16 LE mono, заголовок X-Sample-Rate (16000)
         -> {"text", "language", "provider", "model_id", "audio_duration_seconds", "processing_seconds"}
    GET  /health/live, /health/ready (модель загружена и пробное распознавание прошло)

Наружу не публикуется: доступен только API во внутренней сети compose. Одновременно — одно распознавание,
остальные ждут в очереди с таймаутом. Аудио не сохраняется, текст в лог не пишется.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

log = logging.getLogger("asr")

SAMPLE_RATE = 16000


@dataclass(frozen=True)
class AsrConfig:
    model_dir: Path = Path("/models/gigaam/sherpa-onnx-nemo-transducer-giga-am-v2-russian-2025-04-19")
    model_id: str = "gigaam-v2-rnnt-int8"
    threads: int = 4
    max_audio_s: float = 30.0
    queue_timeout_s: float = 20.0

    provider: str = "sherpa"

    @classmethod
    def from_env(cls) -> "AsrConfig":
        e = os.environ
        provider = e.get("VASYA_ASR_PROVIDER", "sherpa")
        models = {
            "sherpa": cls.model_id,
            "gigaam4": "gigaam-v4-e2e-rnnt-int8",
            "openramble": "openramble-voice-v5.1-q8_0",
        }
        if provider not in models:
            raise SystemExit(f"Неизвестный HTTP ASR: {provider}")
        directory = cls.model_dir if provider == "sherpa" else Path("/models") / provider
        return cls(provider=provider, model_dir=Path(e.get("VASYA_ASR_MODEL_DIR", directory)),
                   model_id=e.get("VASYA_ASR_MODEL_ID", models[provider]),
                   threads=int(e.get("VASYA_ASR_THREADS", cls.threads)),
                   max_audio_s=float(e.get("VASYA_ASR_MAX_AUDIO_S", cls.max_audio_s)))


class Engine(Protocol):
    def transcribe(self, pcm: bytes) -> str: ...


class SherpaEngine:
    """GigaAM v2 RNNT через sherpa-onnx. Загружается один раз; transcribe — из пула потоков."""

    def __init__(self, cfg: AsrConfig) -> None:
        import numpy as np
        import sherpa_onnx
        d = cfg.model_dir
        for name in ("encoder.int8.onnx", "decoder.onnx", "joiner.onnx", "tokens.txt"):
            if not (d / name).is_file():
                raise SystemExit(f"Нет файла модели {name}")
        self.np = np
        self.rec = sherpa_onnx.OfflineRecognizer.from_transducer(
            encoder=str(d / "encoder.int8.onnx"), decoder=str(d / "decoder.onnx"),
            joiner=str(d / "joiner.onnx"), tokens=str(d / "tokens.txt"), num_threads=cfg.threads,
            model_type="nemo_transducer", sample_rate=SAMPLE_RATE, feature_dim=64,
            decoding_method="greedy_search")

    def transcribe(self, pcm: bytes) -> str:
        audio = self.np.frombuffer(pcm, dtype="<i2").astype(self.np.float32) / 32768.0
        stream = self.rec.create_stream()
        stream.accept_waveform(SAMPLE_RATE, audio)
        self.rec.decode_stream(stream)
        return stream.result.text.strip()


def load_engine(cfg: AsrConfig) -> Engine:
    if cfg.provider == "sherpa":
        return SherpaEngine(cfg)
    from .alternatives import load_alternative
    return load_alternative(cfg.provider, cfg.model_dir, cfg.threads)


def create_app(engine_factory: Callable[[], Engine], cfg: AsrConfig) -> FastAPI:
    provider = "sherpa-onnx" if cfg.provider == "sherpa" else cfg.provider
    state: dict = {"engine": None, "ready": False}
    lock = asyncio.Semaphore(1)
    max_bytes = int(cfg.max_audio_s * SAMPLE_RATE) * 2

    async def run(pcm: bytes) -> str:
        try:
            await asyncio.wait_for(lock.acquire(), cfg.queue_timeout_s)
        except TimeoutError:
            raise HTTPException(503, "busy") from None
        # Отмена запроса не останавливает нативный поток. Освобождаем слот по завершении работы.
        job = asyncio.get_running_loop().run_in_executor(None, state["engine"].transcribe, pcm)
        job.add_done_callback(lambda _: lock.release())
        return await asyncio.shield(job)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        t0 = time.monotonic()
        state["engine"] = await asyncio.to_thread(engine_factory)
        try:
            await run(bytes(SAMPLE_RATE))
            state["ready"] = True
            log.info("ASR готов за %.1f с (модель %s, потоков %d)", time.monotonic() - t0,
                     cfg.model_id, cfg.threads)
            yield
        finally:
            state["ready"] = False
            close = getattr(state["engine"], "close", None)
            if close:
                await asyncio.to_thread(close)

    app = FastAPI(title="Vasya ASR", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/health/live")
    async def live() -> dict:
        return {"status": "ok"}

    @app.get("/health/ready")
    async def ready() -> JSONResponse:
        ok = state["ready"]
        return JSONResponse({"status": "ok" if ok else "loading", "provider": provider,
                             "model_id": cfg.model_id},
                            status_code=200 if ok else 503)

    @app.post("/v1/transcribe")
    async def transcribe(request: Request) -> dict:
        if not state["ready"]:
            raise HTTPException(503, "loading")
        if request.headers.get("x-sample-rate") != str(SAMPLE_RATE):
            raise HTTPException(422, "invalid_audio: sample rate")
        declared = request.headers.get("content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > max_bytes):
            raise HTTPException(413, "too long")
        pcm = bytearray()
        async for chunk in request.stream():          # не больше лимита в памяти
            pcm += chunk
            if len(pcm) > max_bytes:
                raise HTTPException(413, "too long")
        if not pcm or len(pcm) % 2:
            raise HTTPException(422, "invalid_audio")
        if cfg.provider == "gigaam4" and len(pcm) < 320 * 2:
            raise HTTPException(422, "invalid_audio: shorter than 20 ms")
        t0 = time.monotonic()
        try:
            text = await run(bytes(pcm))
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001 — аудио и текст в лог не пишем
            log.error("распознавание не удалось: %s", exc.__class__.__name__)
            raise HTTPException(500, "model_error") from None
        dur, took = len(pcm) / 2 / SAMPLE_RATE, time.monotonic() - t0
        log.info("распознано: %.2f с аудио за %.2f с -> %d символов", dur, took, len(text))
        return {"text": text, "language": "ru", "provider": provider, "model_id": cfg.model_id,
                "audio_duration_seconds": round(dur, 3), "processing_seconds": round(took, 3)}

    return app


def main() -> None:
    import uvicorn
    p = argparse.ArgumentParser(description="ASR-сервис «Васи»")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8002)
    args = p.parse_args()
    logging.basicConfig(level="INFO", format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = AsrConfig.from_env()
    uvicorn.run(create_app(lambda: load_engine(cfg), cfg), host=args.host, port=args.port,
                log_level="warning", server_header=False)


if __name__ == "__main__":
    main()
