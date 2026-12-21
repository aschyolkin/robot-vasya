"""TTS-сервис «Васи» (ТЗ server/03). Silero v5_6_ru с rubberband или GigaEdge VITS.
API готовит текст через services/text_norm и tts_lexicon, передаёт текст или сегменты.

    POST /v1/synthesize {"text": "..."} -> audio/L16 (PCM int16 LE mono), заголовок X-Sample-Rate
    GET  /health/live, /health/ready (модель загружена и пробный синтез прошёл)

Наружу не публикуется: доступен только API во внутренней сети compose. Одновременно — один синтез
(CPU), остальные ждут в очереди с таймаутом.
"""

from __future__ import annotations

import argparse
import asyncio
import html
import logging
import os
import shutil
import subprocess
import tempfile
import time
import wave
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import Callable, Literal, Protocol

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

log = logging.getLogger("tts")


@dataclass(frozen=True)
class VoiceConfig:
    model_path: Path = Path("/models/silero/v5_6_ru.pt")
    speaker: str = "eugene"
    ssml_pitch: str = "low"          # x-low | low | medium | high | x-high | "" (без SSML)
    semitones: float = 5.0           # сдвиг rubberband (0 — без обработки)
    formant: str = "shifted"         # shifted — тембр сдвигается вместе с высотой; preserved — нет
    sample_rate: int = 24000         # = downlink протокола
    threads: int = 4
    max_chars: int = 600
    queue_timeout_s: float = 20.0

    engine: str = "silero"
    gigaedge_model: Path = Path("/models/gigaedge/tts/model")
    gigaedge_voice: str = "voice_2"
    ruaccent: bool = False
    ruaccent_model: Path = Path("/models/ruaccent-v1")

    def __post_init__(self) -> None:
        if self.engine not in ("silero", "gigaedge"):
            raise ValueError("VASYA_TTS_ENGINE должен быть silero или gigaedge")
        if self.engine == "gigaedge" and self.gigaedge_voice not in ("voice_1", "voice_2"):
            raise ValueError("VASYA_TTS_GIGAEDGE_VOICE должен быть voice_1 или voice_2")

    @property
    def voice(self) -> str:
        return self.gigaedge_voice if self.engine == "gigaedge" else self.speaker

    @classmethod
    def from_env(cls) -> "VoiceConfig":
        e = os.environ
        accent = e.get("VASYA_TTS_RUACCENT", "false").lower()
        if accent not in ("true", "false"):
            raise ValueError("VASYA_TTS_RUACCENT должен быть true или false")
        return cls(engine=e.get("VASYA_TTS_ENGINE", cls.engine),
                   ruaccent=accent == "true",
                   ruaccent_model=Path(e.get("VASYA_TTS_RUACCENT_MODEL", cls.ruaccent_model)),
                   gigaedge_model=Path(e.get("VASYA_TTS_GIGAEDGE_MODEL", cls.gigaedge_model)),
                   gigaedge_voice=e.get("VASYA_TTS_GIGAEDGE_VOICE", cls.gigaedge_voice),
                   model_path=Path(e.get("VASYA_TTS_MODEL", cls.model_path)),
                   speaker=e.get("VASYA_TTS_SPEAKER", cls.speaker),
                   ssml_pitch=e.get("VASYA_TTS_SSML_PITCH", cls.ssml_pitch),
                   semitones=float(e.get("VASYA_TTS_SEMITONES", cls.semitones)),
                   formant=e.get("VASYA_TTS_FORMANT", cls.formant),
                   threads=int(e.get("VASYA_TTS_THREADS", cls.threads)),
                   max_chars=int(e.get("VASYA_TTS_MAX_CHARS", cls.max_chars)))


class Engine(Protocol):
    sample_rate: int

    def synthesize(self, text: str) -> bytes: ...

    def synthesize_segments(self, segments: list["SegmentIn"], stop: Event) -> bytes: ...


PITCHES = ("x-low", "low", "medium", "high", "x-high")


def ssml_for(text: str, pitch: str) -> str | None:
    if not pitch:
        return None
    return f'<speak><prosody pitch="{pitch}">{html.escape(text, quote=False)}</prosody></speak>'


def ssml_from_segments(segments: list["SegmentIn"], base_pitch: str) -> str:
    """Сегменты (разметка сарказма от API) -> SSML. Значения только из белого списка, текст экранируется.
    Высота сегмента — ступени относительно базовой (eugene-low: +2 -> high, -1 -> x-low)."""
    base = PITCHES.index(base_pitch) if base_pitch in PITCHES else 2
    parts = []
    for seg in segments:
        if seg.break_ms:
            parts.append(f'<break time="{seg.break_ms}ms"/>')
            continue
        text = html.escape(seg.text, quote=False)
        if not text.strip():
            continue
        attrs = f'pitch="{PITCHES[max(0, min(len(PITCHES) - 1, base + seg.pitch_step))]}"'
        if seg.rate:
            attrs += f' rate="{seg.rate}"'
        parts.append(f"<prosody {attrs}>{text}</prosody>")
    return "<speak>" + " ".join(parts) + "</speak>"


def pitch_shift(pcm: bytes, sample_rate: int, semitones: float, formant: str,
                run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> bytes:
    """rubberband-cli: WAV во временный каталог (tmpfs), сдвиг, обратно в PCM."""
    if not semitones:
        return pcm
    with tempfile.TemporaryDirectory(prefix="tts-") as tmp:
        src, dst = Path(tmp, "in.wav"), Path(tmp, "out.wav")
        with wave.open(str(src), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(sample_rate); w.writeframes(pcm)
        cmd = ["rubberband", "--quiet", "--pitch", str(semitones)]
        if formant == "preserved":
            cmd.append("--formant")
        run([*cmd, str(src), str(dst)], check=True, timeout=30, capture_output=True)
        with wave.open(str(dst)) as w:
            if w.getframerate() != sample_rate or w.getsampwidth() != 2 or w.getnchannels() != 1:
                raise RuntimeError("rubberband: неожиданный формат")
            return w.readframes(w.getnframes())


class SileroEngine:
    """Silero v5_6_ru на CPU. Загружается один раз; synthesize вызывается из пула потоков."""

    def __init__(self, cfg: VoiceConfig) -> None:
        import torch
        torch.set_num_threads(cfg.threads)
        self.torch, self.cfg = torch, cfg
        self.sample_rate = cfg.sample_rate
        self.model = torch.package.PackageImporter(str(cfg.model_path)).load_pickle("tts_models", "model")
        self.model.to(torch.device("cpu"))
        if cfg.speaker not in self.model.speakers:
            raise SystemExit(f"Нет голоса {cfg.speaker!r} в модели")
        if cfg.semitones and not shutil.which("rubberband"):
            raise SystemExit("Нет rubberband-cli")
        if cfg.ruaccent:
            from .accent import SileroAccent
            self.stresser = SileroAccent()
            self.stresser.load_ruaccent(cfg.ruaccent_model)

    def synthesize(self, text: str) -> bytes:
        if self.cfg.ruaccent:
            text = self.stresser.mark(text)
        ssml = ssml_for(text, self.cfg.ssml_pitch)
        return self._run({"ssml_text": ssml} if ssml else {"text": text})

    def synthesize_segments(self, segments: list["SegmentIn"], stop: Event) -> bytes:
        if not self.cfg.ssml_pitch:
            return self.synthesize(" ".join(s.text.strip() for s in segments if s.text.strip()))
        if self.cfg.ruaccent:
            segments = [s if s.break_ms else s.model_copy(update={"text": self.stresser.mark(s.text)})
                        for s in segments]
        return self._run({"ssml_text": ssml_from_segments(segments, self.cfg.ssml_pitch)})

    def _run(self, kw: dict) -> bytes:
        with self.torch.inference_mode():
            audio = self.model.apply_tts(speaker=self.cfg.speaker, sample_rate=self.sample_rate, **kw)
        pcm = (audio.clamp(-1, 1) * 32767).to(self.torch.int16).numpy().tobytes()
        return pitch_shift(pcm, self.sample_rate, self.cfg.semitones, self.cfg.formant)


class SegmentIn(BaseModel):
    text: str = Field("", max_length=600)
    pitch_step: int = Field(0, ge=-2, le=3)
    rate: Literal["slow", "fast"] | None = None
    break_ms: int = Field(0, ge=0, le=1500)


class SynthRequest(BaseModel):
    """Либо text (простая фраза), либо segments (фраза с интонационной разметкой)."""
    text: str = ""
    segments: list[SegmentIn] = Field(default_factory=list, max_length=40)


def create_engine(cfg: VoiceConfig) -> Engine:
    if cfg.engine == "gigaedge":
        from .gigaedge import GigaEdgeEngine
        return GigaEdgeEngine(cfg)
    return SileroEngine(cfg)


def create_app(engine_factory: Callable[[], Engine], cfg: VoiceConfig) -> FastAPI:
    state: dict = {"engine": None, "ready": False}
    lock = asyncio.Semaphore(1)

    async def run(text: str, segments: list[SegmentIn] | None = None, request: Request | None = None) -> bytes:
        engine = state["engine"]
        if cfg.engine == "gigaedge" and not segments:
            if len(text) > 600:
                raise HTTPException(413, "too long")
            segments = [SegmentIn(text=text)]
        try:
            await asyncio.wait_for(lock.acquire(), cfg.queue_timeout_s)
        except TimeoutError:
            raise HTTPException(503, "busy") from None
        stop = Event()
        if segments:
            job = asyncio.to_thread(engine.synthesize_segments, segments, stop)
        else:
            job = asyncio.to_thread(engine.synthesize, text)
        # Отмена HTTP-задачи не останавливает поток. Семафор освобождаем только по завершении синтеза.
        worker = asyncio.create_task(job)
        worker.add_done_callback(lambda done: lock.release())
        try:
            if request is not None and cfg.engine == "gigaedge":
                while not worker.done():
                    if await request.is_disconnected():
                        stop.set()
                        break
                    await asyncio.wait({worker}, timeout=0.05)
            return await asyncio.shield(worker)
        finally:
            stop.set()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        t0 = time.monotonic()
        state["engine"] = await asyncio.to_thread(engine_factory)
        if not await run("Готово."):
            raise RuntimeError("Пробный синтез не вернул аудио")
        state["ready"] = True
        log.info("TTS готов за %.1f с (движок %s, голос %s)", time.monotonic() - t0, cfg.engine, cfg.voice)
        yield

    app = FastAPI(title="Vasya TTS", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/health/live")
    async def live() -> dict:
        return {"status": "ok"}

    @app.get("/health/ready")
    async def ready() -> JSONResponse:
        ok = state["ready"]
        info = {"status": "ok" if ok else "loading", "engine": cfg.engine, "voice": cfg.voice,
                "sample_rate": cfg.sample_rate}
        if cfg.ruaccent:
            stresser = state["engine"].stresser
            info.update(ruaccent=stresser.accent is not None, accent_errors=stresser.accent_errors)
        return JSONResponse(info, status_code=200 if ok else 503)

    @app.post("/v1/synthesize")
    async def synthesize(req: SynthRequest, request: Request) -> Response:
        if not state["ready"]:
            raise HTTPException(503, "loading")
        if req.segments:
            text = " ".join(s.text.strip() for s in req.segments if s.text.strip())
        else:
            text = req.text.strip()
        if not text:
            raise HTTPException(422, "empty")
        if len(text) > cfg.max_chars:
            raise HTTPException(413, "too long")
        t0 = time.monotonic()
        try:
            pcm = await run(text, req.segments, request)
            if not pcm:
                raise HTTPException(422, "empty")
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001 — текст фразы в лог не пишем
            log.error("синтез не удался: %s", exc.__class__.__name__)
            raise HTTPException(500, "synthesis failed") from None
        log.info("синтез: %d символов -> %.2f с аудио за %.2f с", len(text),
                 len(pcm) / 2 / engine_rate(state), time.monotonic() - t0)
        return Response(pcm, media_type="audio/L16",
                        headers={"X-Sample-Rate": str(engine_rate(state)), "X-Channels": "1"})

    return app


def engine_rate(state: dict) -> int:
    return state["engine"].sample_rate


def main() -> None:
    import uvicorn
    p = argparse.ArgumentParser(description="TTS-сервис «Васи»")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8001)
    args = p.parse_args()
    logging.basicConfig(level="INFO", format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = VoiceConfig.from_env()
    uvicorn.run(create_app(lambda: create_engine(cfg), cfg), host=args.host, port=args.port,
                log_level="warning", server_header=False)


if __name__ == "__main__":
    main()
