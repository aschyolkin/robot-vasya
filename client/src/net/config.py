"""Настройки сетевого клиента из окружения (systemd EnvironmentFile). Токен в лог не попадает."""

from __future__ import annotations

import os
import re
import socket
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import core.states  # noqa: F401  (добавляет ~/robot в sys.path для пакета protocol)
from protocol import ListenMode
from protocol.audio import ALLOWED_FRAME_MS, DEFAULT_FRAME_MS

ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,64}")
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


class ConfigError(ValueError):
    """Неверная настройка. Текст без значений секретов."""


@dataclass(frozen=True)
class ClientConfig:
    url: str
    token: str = field(repr=False)
    device_id: str
    client_id: str
    hello_timeout_s: float = 10.0
    open_timeout_s: float = 10.0
    backoff_initial_s: float = 1.0
    backoff_max_s: float = 30.0
    # Сервер сам шлёт ping каждые 30 с; свой ping клиента нужен для задержки в статусной строке
    # и чтобы заметить «тихо умершее» соединение. 30 + 90 с ≈ 120 с тишины upstream.
    ping_interval_s: float = 30.0
    ping_timeout_s: float = 90.0
    frame_ms: int = DEFAULT_FRAME_MS
    mode: ListenMode = ListenMode.MANUAL
    # Звук (client/02): "" — нет устройства (тестовый uplink / только рот); иначе alsa[:dev] | pipewire[:цель]
    capture: str = ""
    playback: str = ""
    max_talk_s: float = 15.0        # фраза с микрофона дольше — listen stop сам
    # Режим без кнопки (server/04): микрофон открыт постоянно, сервер сам ловит «Вася» и конец фразы.
    hands_free: bool = False
    mic_gain: float = 1.0           # программное усиление микрофона (2.0 = вдвое громче), перед Opus
    # Слать микрофон и во время ответа (перебивание речью). Только с подавлением эха — иначе Вася
    # услышит сам себя из динамика и перебьёт сам себя.
    barge_in: bool = False
    playback_metrics: bool = False
    adaptive_echo_tail: bool = False
    playback_buffer_ms: int | None = None

    def __post_init__(self) -> None:
        validate_url(self.url)
        if not self.token:
            raise ConfigError("пустой токен устройства (VASYA_DEVICE_TOKEN / VASYA_DEVICE_TOKEN_FILE)")
        if any(c in self.token for c in "\r\n"):
            raise ConfigError("токен устройства содержит перевод строки")
        for name, value in (("Device-Id", self.device_id), ("Client-Id", self.client_id)):
            if not ID_RE.fullmatch(value):
                raise ConfigError(f"{name} должен соответствовать [A-Za-z0-9._:-]{{1,64}}")
        if self.frame_ms not in ALLOWED_FRAME_MS:
            raise ConfigError(f"кадр {self.frame_ms} мс: допустимо {ALLOWED_FRAME_MS}")
        if not 0 < self.backoff_initial_s <= self.backoff_max_s:
            raise ConfigError("нужно 0 < backoff_initial_s <= backoff_max_s")
        for spec in (self.capture, self.playback):
            if spec:
                from .audio_io import AudioDeviceError, parse_spec
                try:
                    parse_spec(spec)
                except AudioDeviceError as exc:
                    raise ConfigError(str(exc)) from None
        if self.hands_free and not self.capture:
            raise ConfigError("режим без кнопки требует микрофон (VASYA_AUDIO_CAPTURE / --mic)")
        if self.playback_buffer_ms is not None and not 0 <= self.playback_buffer_ms <= 500:
            raise ConfigError("playback_buffer_ms: нужно 0 … 500")
        if not 0.1 <= self.mic_gain <= 16:
            raise ConfigError("mic_gain: нужно 0.1 … 16")
        if not 0 < self.max_talk_s <= 30:
            raise ConfigError("max_talk_s: нужно 0 < … <= 30 (лимит фразы сервера)")
        if self.hello_timeout_s <= 0 or self.open_timeout_s <= 0:
            raise ConfigError("таймауты должны быть > 0")

    @property
    def insecure(self) -> bool:
        """ws:// не на loopback: трафик и токен идут открыто — только доверенная сеть."""
        parts = urlsplit(self.url)
        return parts.scheme == "ws" and (parts.hostname or "") not in LOCAL_HOSTS

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None, **override) -> "ClientConfig":
        env = os.environ if env is None else env
        url = override.pop("url", None) or env.get("VASYA_SERVER_URL", "")
        if not url:
            raise ConfigError("не задан адрес сервера (VASYA_SERVER_URL или --server)")
        device_id = env.get("VASYA_DEVICE_ID") or default_device_id()
        values = dict(url=url, token=read_token(env), device_id=device_id,
                      client_id=env.get("VASYA_CLIENT_ID") or f"{device_id}-face")
        for key, name, conv in (("hello_timeout_s", "VASYA_HELLO_TIMEOUT_S", float),
                                ("backoff_max_s", "VASYA_BACKOFF_MAX_S", float),
                                ("frame_ms", "VASYA_FRAME_MS", int),
                                ("max_talk_s", "VASYA_MAX_TALK_S", float),
                                ("mic_gain", "VASYA_MIC_GAIN", float),
                                ("capture", "VASYA_AUDIO_CAPTURE", str),
                                ("playback", "VASYA_AUDIO_PLAYBACK", str),
                                ("hands_free", "VASYA_HANDS_FREE", _flag),
                                ("barge_in", "VASYA_BARGE_IN", _flag),
                                ("playback_metrics", "VASYA_PLAYBACK_METRICS", _flag),
                                ("playback_buffer_ms", "VASYA_PLAYBACK_BUFFER_MS", int),
                                ("adaptive_echo_tail", "VASYA_ADAPTIVE_ECHO_TAIL", _flag)):
            if env.get(name):
                try:
                    values[key] = conv(env[name])
                except ValueError as exc:
                    raise ConfigError(f"{name}: неверное значение") from exc
        values.update(override)
        return cls(**values)


def _flag(value: str) -> bool:
    v = value.strip().lower()
    if v in ("1", "true", "yes", "on"):
        return True
    if v in ("0", "false", "no", "off"):
        return False
    raise ValueError(value)


def validate_url(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme not in ("ws", "wss") or not parts.hostname:
        raise ConfigError("адрес сервера должен быть ws://host[:port]/path или wss://…")
    if parts.username or parts.password or parts.query or parts.fragment:
        # токен — только в заголовке Authorization (ТЗ client/03 «Security»)
        raise ConfigError("в адресе сервера не должно быть логина/пароля, ?query и #fragment")


def read_token(env: dict[str, str]) -> str:
    path = env.get("VASYA_DEVICE_TOKEN_FILE")
    if path:
        try:
            return Path(path).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise ConfigError(f"не прочитан файл токена VASYA_DEVICE_TOKEN_FILE "
                              f"({exc.__class__.__name__})") from exc
    token = env.get("VASYA_DEVICE_TOKEN", "").strip()
    if token:
        return token
    # запуск вручную на ПК/ноутбуке: токен пользователя по умолчанию (0600), чтобы не тащить его в команду
    default = Path.home() / ".config" / "vasya" / "device.token"
    try:
        return default.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def default_device_id() -> str:
    """Стабильный ID без личных данных: первые 12 символов /etc/machine-id, иначе имя хоста."""
    try:
        mid = Path("/etc/machine-id").read_text(encoding="ascii").strip()
        if re.fullmatch(r"[0-9a-f]{12,}", mid):
            return f"vasya-{mid[:12]}"
    except OSError:
        pass
    host = re.sub(r"[^A-Za-z0-9._-]", "-", socket.gethostname())[:58] or "box"
    return f"vasya-{host}"
