"""FastAPI-приложение сервера «Васи».

    cd ~/robot && VASYA_AUTH_TOKEN=... python -m server.api.main --host 127.0.0.1 --port 8000

Эндпоинты: GET /health/live, GET /health/ready, GET /api/v1/status (bearer), WS /xiaozhi/v1/;
память/история (bearer, server/09): GET /api/v1/memories, DELETE /api/v1/memories/{id},
DELETE /api/v1/history.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import hmac
import logging
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Callable

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse

from ..core.config import Settings
from ..core.dialog_controller import CACHEABLE
from ..services.speech_output import SpeechCache
from ..core.session_manager import SessionManager, new_session_id
from ..protocol import opus
from ..protocol.xiaozhi_v1 import CLOSE_NORMAL
from ..providers import factory
from ..services.providers import Providers
from ..storage import Store, StoreError, ToolCallRecord, build_store
from ..tools.builtin import register_builtin
from ..integrations.n8n import N8nClient
from ..tools.memory_tools import register_memory_tools
from ..tools.n8n_tools import register_n8n_tools
from ..tools.registry import AuditEntry, FinishAction, ToolRegistry
from .websocket import device_endpoint

log = logging.getLogger("server")
VERSION = "0.1.0"
WS_PATH = "/xiaozhi/v1/"
MAINTENANCE_S = 3600          # очистка по сроку хранения раз в час
STORE_RETRY_S = 30            # БД недоступна при старте — повтор


@dataclass
class AppState:
    settings: Settings
    providers: Providers
    sessions: SessionManager
    started_at: float
    tools: ToolRegistry
    store: Store
    secrets: tuple[str, ...] = ()
    store_up: bool = False
    vad_factory: Callable[[], Any] | None = None     # режим «без кнопки» (server/04)
    speaker: Any = None                              # отпечаток голоса позвавшего (server/04)

    def server_info(self) -> dict:
        """Сводка для инструмента get_server_status (без идентификаторов устройств и секретов)."""
        return {"version": VERSION, "uptime_s": round(time.monotonic() - self.started_at),
                "sessions": len(self.sessions.sessions()),
                "providers": {"asr": self.providers.asr.name, "llm": self.providers.llm.name,
                              "tts": self.providers.tts.name}}


def create_app(settings: Settings | None = None, providers: Providers | None = None,
               session_id_factory: Callable[[], str] = new_session_id,
               tools: ToolRegistry | None = None, store: Store | None = None,
               vad_factory: Callable[[], Any] | None = None,
               speaker: Any = None) -> FastAPI:
    settings = settings or Settings.from_env()
    texts = [t.strip() for t in settings.mock_asr_texts.split("|") if t.strip()]
    providers = providers or factory.build(
        settings.asr_provider, settings.llm_provider, settings.tts_provider, texts or None,
        tts_url=settings.tts_url, asr_url=settings.asr_url,
        timeout_s=settings.provider_timeout_s, settings=settings)
    cache = SpeechCache(settings.tts_cache_bytes, settings.tts_profile, CACHEABLE)
    providers.speech_cache = cache
    secrets = tuple(s for s in (settings.auth_token.get_secret_value(),
                                settings.deepseek_api_key.get_secret_value(),
                                settings.db_dsn.get_secret_value(),
                                settings.n8n_token.get_secret_value()) if s)
    n8n: N8nClient | None = None
    if settings.n8n_url:
        n8n = N8nClient(settings.n8n_url, settings.n8n_token.get_secret_value(),
                        timeout_s=settings.n8n_timeout_s)
    store = store or build_store(settings.db_dsn.get_secret_value())
    if tools is None:
        tools = ToolRegistry(secrets_to_redact=secrets)
        register_builtin(tools, timezone=settings.timezone)
        if settings.memory_enabled:
            register_memory_tools(tools, store)
        if n8n is not None:
            names = register_n8n_tools(tools, n8n, settings)
            log.info("n8n: инструменты %s", ", ".join(names) or "нет (не заданы настройки)")
    if vad_factory is None and settings.vad_model:
        from ..services.vad import build_vad_factory
        vad_factory = build_vad_factory(settings.vad_model, threshold=settings.vad_threshold,
                                        silence_ms=settings.vad_silence_ms, adaptive_ms=settings.vad_adaptive_ms,
                                        max_speech_s=min(25.0, settings.max_utterance_s))
    log.info("режим без кнопки (VAD, «Вася», перебивание): %s",
             "доступен" if vad_factory else "выключен (нет VASYA_VAD_MODEL)")
    if speaker is None and settings.speaker_model:
        from ..services.speaker import build_speaker_embedder
        speaker = build_speaker_embedder(settings.speaker_model)
    log.info("привязка диалога к голосу: %s", "включена" if speaker else "выключена (нет VASYA_SPEAKER_MODEL)")
    state = AppState(settings, providers, SessionManager(session_id_factory), time.monotonic(),
                     tools, store, secrets, vad_factory=vad_factory, speaker=speaker)
    background: set[asyncio.Task] = set()

    async def save_audit(entry: AuditEntry) -> int:
        session = next((s for s in state.sessions.sessions() if s.session_id == entry.session_id), None)
        rec = ToolCallRecord(entry.session_id, entry.request_id, entry.call_id, entry.tool,
                             entry.category, entry.read_only, entry.status, entry.error_code,
                             entry.duration_ms, entry.arg_keys, entry.confirmation_id,
                             dt.datetime.fromtimestamp(entry.ts, dt.timezone.utc))
        async with asyncio.timeout(3.0):
            return await store.add_tool_call(session.device_id if session else None, rec)

    async def begin_action(entry: AuditEntry) -> FinishAction:
        """До побочного эффекта фиксируем намерение. Потеря ответа оставит started."""
        key = await save_audit(entry)

        async def finish(result: AuditEntry) -> None:
            async with asyncio.timeout(3.0):
                await store.finish_tool_call(key, result.status, result.error_code, result.duration_ms)
        return finish

    def on_audit(entry: AuditEntry) -> None:
        """Чтение и попытки вызова без выполнения действия пишем фоном."""
        if not state.store_up or len(background) >= 64:
            log.warning("фоновый аудит пропущен: хранилище недоступно или очередь полна")
            return

        async def write() -> None:
            try:
                await save_audit(entry)
            except (StoreError, asyncio.TimeoutError) as exc:
                log.warning("аудит не записан: %s", exc.__class__.__name__)
        task = asyncio.get_running_loop().create_task(write())
        background.add(task)
        task.add_done_callback(background.discard)

    tools.on_audit = on_audit
    tools.begin_action = begin_action

    async def maintenance() -> None:
        """Подключить хранилище (с повтором) и раз в час чистить по срокам хранения."""
        while not state.store_up:
            try:
                await store.start()
                state.store_up = True
                log.info("хранилище: %s", store.name)
            except StoreError as exc:
                log.error("хранилище недоступно (%s), повтор через %d с", exc, STORE_RETRY_S)
                await asyncio.sleep(STORE_RETRY_S)
        while True:
            try:
                r = await store.purge(history_days=settings.history_retention_days,
                                      audit_days=settings.audit_retention_days)
                if r.messages or r.tool_calls or r.sessions:
                    log.info("очистка по сроку: сообщений %d, вызовов %d, сессий %d",
                             r.messages, r.tool_calls, r.sessions)
            except StoreError as exc:
                log.warning("очистка по сроку не удалась: %s", exc)
            await asyncio.sleep(MAINTENANCE_S)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if not settings.auth_configured:
            log.error("VASYA_AUTH_TOKEN не задан — устройства подключиться не смогут")
        log.info("история диалогов: %s; долговременная память: %s",
                 f"сохраняется {settings.history_retention_days} дн." if settings.history_enabled
                 else "не сохраняется", "включена" if settings.memory_enabled else "выключена")
        task = asyncio.create_task(maintenance(), name="storage-maintenance")
        warming = None
        if cache.budget and cache.profile:
            warming = asyncio.create_task(cache.warm(providers.tts, settings.provider_timeout_s),
                                          name="tts-cache-warmup")
        try:
            try:
                await asyncio.wait_for(_until(lambda: state.store_up), 5.0)
            except asyncio.TimeoutError:
                pass
            yield
        finally:
            if warming:
                warming.cancel()
                await asyncio.gather(warming, return_exceptions=True)
            await state.sessions.close_all(CLOSE_NORMAL)
            cache.clear()
            task.cancel()
            await asyncio.gather(task, *background, return_exceptions=True)
            await store.close()
            if n8n is not None:
                await n8n.close()

    app = FastAPI(title="Vasya server", version=VERSION, lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.state.vasya = state

    @app.get("/health/live")
    async def live() -> dict:
        return {"status": "ok"}

    @app.get("/health/ready")
    async def ready() -> JSONResponse:
        checks = await providers.readiness()
        checks["opus"] = opus.available()
        checks["storage"] = state.store_up and await store.ready()
        checks["auth"] = settings.auth_configured
        ok = all(checks.values())
        return JSONResponse({"status": "ok" if ok else "degraded", "checks": checks},
                            status_code=200 if ok else 503)

    def check_auth(authorization: str) -> None:
        token = settings.auth_token.get_secret_value()
        scheme, _, value = authorization.partition(" ")
        if not token or scheme.lower() != "bearer" or not hmac.compare_digest(
                value.strip().encode(), token.encode()):
            raise HTTPException(401, "unauthorized")

    async def guarded(coro):
        try:
            return await asyncio.wait_for(coro, 5.0)
        except (StoreError, asyncio.TimeoutError):
            raise HTTPException(503, "storage unavailable") from None

    @app.get("/api/v1/memories")
    async def memories(authorization: str = Header(default="")) -> dict:
        """Вся долговременная память (просмотр владельцем; запись — только голосом с подтверждением)."""
        check_auth(authorization)
        items = await guarded(store.all_memories(500))
        return {"enabled": settings.memory_enabled,
                "items": [{"id": m.id, "device_id": m.device_id, "created_at": m.created_at.isoformat(),
                           "category": m.category, "source": m.source, "text": m.content}
                          for m in items]}

    @app.delete("/api/v1/memories/{memory_id}")
    async def delete_memory(memory_id: int, authorization: str = Header(default="")) -> dict:
        check_auth(authorization)
        n = await guarded(store.delete_memories(None, [memory_id]))
        if not n:
            raise HTTPException(404, "not found")
        return {"deleted": n}

    @app.delete("/api/v1/history")
    async def delete_history(authorization: str = Header(default="")) -> dict:
        """Стереть всю сохранённую историю диалогов (контекст текущих сессий в памяти не трогается)."""
        check_auth(authorization)
        return {"deleted": await guarded(store.delete_history(None))}

    @app.get("/api/v1/status")
    async def status(authorization: str = Header(default="")) -> dict:
        check_auth(authorization)
        now = time.monotonic()
        return {
            "version": VERSION,
            "uptime_s": round(now - state.started_at),
            "speech": {"wake_mode": settings.wake_mode if settings.asr_mode == "recording" else "off",
                       "gigaedge_threshold": settings.wake_gigaedge,
                       "livekit_threshold": settings.wake_livekit,
                       "eou": settings.eou_enabled, "eou_threshold": settings.eou_threshold,
                       "tts_profile": settings.tts_profile},
            "providers": {"asr": providers.asr.name, "llm": providers.llm.name,
                          "tts": providers.tts.name},
            # без device_id/client_id: статус — для мониторинга, не для идентификации
            "sessions": [{"state": s.controller.state.value, "age_s": round(now - s.started_at),
                          "stats": s.controller.stats,
                          **({"timing_ms": s.controller.timing.events,
                              "session_id": s.controller.session_id,
                              "request_id": str(s.controller.request_id)} if settings.timing else {}),
                          "device_mcp": sorted(s.controller.device.tools)
                          if s.controller.device and s.controller.device.ready else None}
                         for s in state.sessions.sessions()],
            "tools": state.tools.names(),
            # расход LLM с запуска (токены — для контроля стоимости)
            "tts_cache": cache.stats(),
            "llm_usage": dict(getattr(providers.llm, "usage", {}) or {}),
            "n8n": dict(n8n.calls) if n8n is not None else None,
            "storage": {"backend": store.name, "up": state.store_up,
                        "history": settings.history_enabled, "memory": settings.memory_enabled},
            # аудит вызовов: без значений аргументов (там может быть речь пользователя)
            "tool_audit": [e.to_dict() for e in list(state.tools.audit)[-20:]],
        }

    app.add_api_websocket_route(WS_PATH, device_endpoint)
    return app


async def _until(cond, step: float = 0.05) -> None:
    while not cond():
        await asyncio.sleep(step)


def main() -> None:
    import uvicorn

    from protocol.codec import MAX_JSON_BYTES

    p = argparse.ArgumentParser(description="Сервер «Васи» (FastAPI)")
    p.add_argument("--host", default="127.0.0.1", help="адрес (по умолчанию только локально)")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--log-level", default="info")
    args = p.parse_args()
    logging.basicConfig(level=args.log_level.upper(),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)   # строка на каждый запрос к DeepSeek/TTS — лишнее
    uvicorn.run(create_app(), host=args.host, port=args.port, log_level=args.log_level,
                ws_max_size=MAX_JSON_BYTES, ws_ping_interval=30, ws_ping_timeout=30,
                proxy_headers=False, server_header=False)


if __name__ == "__main__":
    main()
