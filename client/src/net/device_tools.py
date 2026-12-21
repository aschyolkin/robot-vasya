"""MCP-инструменты приставки (ТЗ server/06 «Device MCP», имена — как upstream, см. protocol/UPSTREAM.md).

Белый список и проверка аргументов — protocol.mcp (DeviceMcpServer, DEVICE_TOOLS). Здесь только
обработчики. Никаких reboot/shell/файлов/SSH: регистрировать можно лишь имена из DEVICE_TOOLS.

* self.get_device_status — громкость, яркость, состояние ассистента, сеть, температура SoC.
* self.audio_speaker.set_volume — значение запоминается; звука на приставке пока нет (client/02),
  тогда же оно начнёт применяться к ALSA. Субтитр на лице показывает новое значение.
* self.screen.set_brightness — у HDMI-монитора нет подсветки в sysfs и DDC/CI не настроен:
  яркость программная — кадр лица затемняется (не темнее 10 %, см. face.runner.MIN_BRIGHTNESS).

Настройки переживают перезапуск: JSON в $STATE_DIRECTORY (systemd StateDirectory=vasya) или
$VASYA_STATE_DIR; без каталога — только в памяти.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Any, Callable

import core.states  # noqa: F401  (путь к пакету protocol)
from protocol.mcp import DeviceMcpServer

log = logging.getLogger(__name__)

SETTINGS_FILE = "device-settings.json"
DEFAULTS = {"volume": 70, "brightness": 100}


def state_dir_from_env() -> Path | None:
    raw = os.environ.get("STATE_DIRECTORY") or os.environ.get("VASYA_STATE_DIR")
    return Path(raw.split(":")[0]) if raw else None


class DeviceSettings:
    """Громкость/яркость с сохранением на диск (атомарная запись)."""

    def __init__(self, state_dir: Path | None = None) -> None:
        self._lock = threading.Lock()
        self._path = state_dir / SETTINGS_FILE if state_dir else None
        self._values = dict(DEFAULTS)
        if self._path is not None:
            try:
                data = json.loads(self._path.read_text(encoding="utf-8"))
                for key in DEFAULTS:
                    v = data.get(key)
                    if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 100:
                        self._values[key] = v
            except FileNotFoundError:
                pass
            except (OSError, ValueError) as exc:
                log.warning("Настройки устройства не прочитаны (%s) — по умолчанию",
                            exc.__class__.__name__)

    def get(self, key: str) -> int:
        with self._lock:
            return self._values[key]

    def set(self, key: str, value: int) -> None:
        with self._lock:
            self._values[key] = value
            data = dict(self._values)
        if self._path is None:
            return
        tmp = self._path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(data), encoding="utf-8")
            os.replace(tmp, self._path)
        except OSError as exc:
            log.warning("Настройки устройства не сохранены (%s)", exc.__class__.__name__)


def build_device_mcp(adapter: Any, settings: DeviceSettings, *,
                     state: Callable[[], str] = lambda: "?",
                     status: Any = None) -> DeviceMcpServer:
    """MCP-сервер приставки с тремя инструментами. adapter — FaceAdapter, status — StatusModel."""
    server = DeviceMcpServer()
    adapter.set_brightness(settings.get("brightness"))

    def get_status(args: dict[str, int]) -> dict[str, Any]:
        out: dict[str, Any] = {"volume": settings.get("volume"),
                               "brightness": settings.get("brightness"),
                               "assistant_state": state(),
                               "audio_output": False}   # звука пока нет (этап client/02)
        if status is not None:
            system, rtt = status.snapshot()
            out["network"] = system.net.value
            out["temperature_c"] = round(system.temp_c, 1) if system.temp_c is not None else None
            out["server_rtt_ms"] = round(rtt) if rtt is not None else None
        return out

    def set_volume(args: dict[str, int]) -> bool:
        settings.set("volume", args["volume"])
        adapter.set_caption(f"Громкость: {args['volume']}")
        log.info("MCP: громкость %d (применится со звуком, этап client/02)", args["volume"])
        return True

    def set_brightness(args: dict[str, int]) -> bool:
        settings.set("brightness", args["brightness"])
        adapter.set_brightness(args["brightness"])
        adapter.set_caption(f"Яркость: {args['brightness']}")
        log.info("MCP: яркость %d", args["brightness"])
        return True

    server.register("self.get_device_status", get_status)
    server.register("self.audio_speaker.set_volume", set_volume)
    server.register("self.screen.set_brightness", set_brightness)
    return server
