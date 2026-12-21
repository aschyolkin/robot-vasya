"""Настройки сервера из переменных окружения (секреты — только env/secrets, не в коде и не в логах)."""

from __future__ import annotations

import os
from typing import Literal, Mapping

from pydantic import BaseModel, Field, SecretStr, ValidationError


class Settings(BaseModel):
    # Общий bearer-токен устройств (MVP). Пусто — сервер не принимает ни одно устройство.
    auth_token: SecretStr = SecretStr("")
    vision_source: str = ""
    vision_url: str = ""
    vision_cloud: bool = False
    hello_timeout_s: float = Field(10.0, gt=0, le=60)
    # ограничения аудио (backpressure)
    max_utterance_s: float = Field(30.0, gt=0, le=120)     # длина одной фразы пользователя
    max_frames_per_s: float = Field(60.0, gt=0)            # средняя частота uplink-кадров
    frame_burst: int = Field(60, ge=1)                     # допустимая пачка кадров (джиттер сети)
    max_bad_frames: int = Field(20, ge=1)                  # битых Opus-пакетов подряд до разрыва
    # downlink: отправлять ли TTS в реальном времени (false — для тестов)
    tts_realtime: bool = True
    timing: bool = False
    asr_mode: Literal["recording", "live"] = "recording"
    vad_adaptive_ms: int = Field(0, ge=0, le=3000)
    edge_dir: str = "/models/edge24"
    wake_mode: Literal["off", "shadow", "gigaedge", "livekit"] = "off"
    wake_gigaedge: float = Field(0.5, gt=0, lt=1)
    wake_livekit: float = Field(0.1, gt=0, lt=1)
    eou_enabled: bool = False
    eou_threshold: float = Field(0.95, gt=0, lt=1)
    tts_prefetch: bool = False
    tts_cache_bytes: int = Field(0, ge=0, le=16 * 1024 * 1024)
    tts_profile: str = Field("", max_length=256)
    llm_stream: bool = False
    llm_tools: bool = True
    tts_prebuffer_frames: int = Field(3, ge=0, le=50)
    # провайдеры: пока только mock
    asr_provider: str = "mock"
    llm_provider: str = "mock"
    tts_provider: str = "mock"
    provider_timeout_s: float = Field(30.0, gt=0, le=300)
    # TTS-сервис (server/tts_service) — только внутренний адрес, не от LLM/клиента
    tts_url: str = ""
    asr_url: str = ""
    # режим «без кнопки» (server/04): VAD-модель не задана — режим недоступен
    vad_model: str = ""
    vad_threshold: float = Field(0.5, gt=0, lt=1)
    vad_silence_ms: int = Field(700, ge=200, le=3000)
    # привязка к голосу (server/04): модель не задана — после «Вася» отвечаем любому голосу
    speaker_model: str = ""
    speaker_threshold: float = Field(0.6, gt=0, lt=1)
    debug_asr_text: bool = False                        # ТОЛЬКО для отладки: писать в лог текст услышанных фраз
    followup_s: float = Field(10.0, ge=0, le=120)       # окно диалога после ответа (без «Вася»)
    barge_in: bool = True                                # речь во время ответа прерывает его
    barge_in_ms: int = Field(300, ge=60, le=3000)
    # DeepSeek (server/05): ключ только здесь (env/secrets), модель не хардкодим
    deepseek_api_key: SecretStr = SecretStr("")
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = ""
    llm_effort: str = Field("none", pattern="^(none|low|high|max)$")   # none — без рассуждений (быстрее)
    llm_max_tokens: int = Field(600, ge=50, le=4000)
    llm_temperature: float = Field(1.1, ge=0, le=2)
    llm_history_turns: int = Field(5, ge=0, le=20)       # обменов (5 = 10 сообщений) в контексте LLM
    llm_history_chars: int = Field(4000, ge=0, le=20000)  # и не больше стольких символов истории
    # инструменты (server/06)
    timezone: str = "Europe/Moscow"
    mcp_timeout_s: float = Field(5.0, gt=0, le=30)        # ответ приставки на MCP-запрос
    max_tool_rounds: int = Field(3, ge=1, le=5)           # шагов «LLM -> инструменты -> LLM» на запрос
    # хранилище (server/09): DSN PostgreSQL — секрет; пусто — в памяти процесса
    db_dsn: SecretStr = SecretStr("")
    # история: сохранять транскрипты диалогов (по умолчанию нет — ТЗ RULES), срок хранения
    history_enabled: bool = False
    history_retention_days: int = Field(7, ge=1, le=365)
    history_restore_messages: int = Field(10, ge=0, le=40)  # сколько сообщений вернуть в контекст после переподключения
    history_restore_max_age_h: float = Field(12.0, gt=0, le=24 * 30)
    # долговременная память: по явной просьбе и подтверждению (по умолчанию выключена)
    memory_enabled: bool = False
    memory_prompt_items: int = Field(30, ge=0, le=100)     # сколько записей показывать LLM
    audit_retention_days: int = Field(30, ge=1, le=365)    # аудит вызовов инструментов
    # n8n (server/07): базовый URL (внутренняя сеть Docker) и токен webhook — только из настроек
    n8n_url: str = ""
    n8n_token: SecretStr = SecretStr("")
    n8n_timeout_s: float = Field(8.0, gt=0, le=60)
    # погода (флоу n8n vasya-weather): место задаёт пользователь, сервер не угадывает
    weather_latitude: float | None = Field(None, ge=-90, le=90)
    weather_longitude: float | None = Field(None, ge=-180, le=180)
    weather_place: str = Field("", max_length=60)
    # mock ASR: фразы по кругу через «|» (проверка инструментов без микрофона)
    mock_asr_texts: str = ""

    @property
    def auth_configured(self) -> bool:
        return bool(self.auth_token.get_secret_value())

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env
        fields = {
            "timing": "VASYA_TIMING",
            "asr_mode": "VASYA_ASR_MODE",
            "vad_adaptive_ms": "VASYA_VAD_ADAPTIVE_MS",
            "edge_dir": "VASYA_EDGE_DIR",
            "wake_mode": "VASYA_WAKE_MODE",
            "wake_gigaedge": "VASYA_WAKE_GIGAEDGE",
            "wake_livekit": "VASYA_WAKE_LIVEKIT",
            "eou_enabled": "VASYA_EOU_ENABLED",
            "eou_threshold": "VASYA_EOU_THRESHOLD",
            "tts_prefetch": "VASYA_TTS_PREFETCH",
            "tts_cache_bytes": "VASYA_TTS_CACHE_BYTES",
            "tts_profile": "VASYA_TTS_PROFILE",
            "llm_stream": "VASYA_LLM_STREAM",
            "llm_tools": "VASYA_LLM_TOOLS",

            "auth_token": "VASYA_AUTH_TOKEN",
            "vision_source": "VASYA_VISION_SOURCE",
            "vision_url": "VASYA_VISION_URL",
            "vision_cloud": "VASYA_VISION_CLOUD",
            "hello_timeout_s": "VASYA_HELLO_TIMEOUT_S",
            "max_utterance_s": "VASYA_MAX_UTTERANCE_S",
            "max_frames_per_s": "VASYA_MAX_FRAMES_PER_S",
            "frame_burst": "VASYA_FRAME_BURST",
            "max_bad_frames": "VASYA_MAX_BAD_FRAMES",
            "tts_realtime": "VASYA_TTS_REALTIME",
            "tts_prebuffer_frames": "VASYA_TTS_PREBUFFER_FRAMES",
            "asr_provider": "VASYA_ASR_PROVIDER",
            "llm_provider": "VASYA_LLM_PROVIDER",
            "tts_provider": "VASYA_TTS_PROVIDER",
            "provider_timeout_s": "VASYA_PROVIDER_TIMEOUT_S",
            "tts_url": "VASYA_TTS_URL",
            "asr_url": "VASYA_ASR_URL",
            "vad_model": "VASYA_VAD_MODEL",
            "vad_threshold": "VASYA_VAD_THRESHOLD",
            "vad_silence_ms": "VASYA_VAD_SILENCE_MS",
            "speaker_model": "VASYA_SPEAKER_MODEL",
            "speaker_threshold": "VASYA_SPEAKER_THRESHOLD",
            "debug_asr_text": "VASYA_DEBUG_ASR_TEXT",
            "followup_s": "VASYA_FOLLOWUP_S",
            "barge_in": "VASYA_BARGE_IN",
            "barge_in_ms": "VASYA_BARGE_IN_MS",
            "deepseek_api_key": "DEEPSEEK_API_KEY",
            "deepseek_base_url": "DEEPSEEK_BASE_URL",
            "deepseek_model": "DEEPSEEK_MODEL",
            "llm_effort": "VASYA_LLM_EFFORT",
            "llm_max_tokens": "VASYA_LLM_MAX_TOKENS",
            "llm_temperature": "VASYA_LLM_TEMPERATURE",
            "llm_history_turns": "VASYA_LLM_HISTORY_TURNS",
            "llm_history_chars": "VASYA_LLM_HISTORY_CHARS",
            "db_dsn": "VASYA_DB_DSN",
            "history_enabled": "VASYA_HISTORY_ENABLED",
            "history_retention_days": "VASYA_HISTORY_RETENTION_DAYS",
            "history_restore_messages": "VASYA_HISTORY_RESTORE_MESSAGES",
            "history_restore_max_age_h": "VASYA_HISTORY_RESTORE_MAX_AGE_H",
            "memory_enabled": "VASYA_MEMORY_ENABLED",
            "memory_prompt_items": "VASYA_MEMORY_PROMPT_ITEMS",
            "audit_retention_days": "VASYA_AUDIT_RETENTION_DAYS",
            "n8n_url": "VASYA_N8N_URL",
            "n8n_token": "VASYA_N8N_TOKEN",
            "n8n_timeout_s": "VASYA_N8N_TIMEOUT_S",
            "weather_latitude": "VASYA_WEATHER_LATITUDE",
            "weather_longitude": "VASYA_WEATHER_LONGITUDE",
            "weather_place": "VASYA_WEATHER_PLACE",
            "timezone": "VASYA_TIMEZONE",
            "mcp_timeout_s": "VASYA_MCP_TIMEOUT_S",
            "max_tool_rounds": "VASYA_MAX_TOOL_ROUNDS",
            "mock_asr_texts": "VASYA_MOCK_ASR_TEXTS",
        }
        data = {name: env[var] for name, var in fields.items() if env.get(var, "") != ""}
        try:
            return cls(**data)
        except ValidationError as exc:
            # имена полей без значений: значение может быть секретом
            bad = ", ".join(fields[str(e["loc"][0])] for e in exc.errors() if e["loc"])
            raise SystemExit(f"Неверные настройки окружения: {bad}") from None
