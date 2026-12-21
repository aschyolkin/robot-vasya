"""Данные статусной строки: потокобезопасное хранилище + форматирование для показа.

Пишут: SystemMonitor (сеть, трафик, температура, микрофон) и будущий сетевой клиент (задержка до
сервера). Состояние связи с сервером берётся из состояния ассистента (CONNECTING/OFFLINE).
Читает раз в кадр FaceRunner.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, replace
from enum import Enum

ROBOT_NAME = "Вася"
TEMP_WARN_C = 70.0
SPEECH_TTL = {
    "hearing": 30.0, "recognizing": 8.0, "checking": 3.0,
    "no_wake": 2.5, "unclear": 2.5, "other_voice": 2.5, "asr_error": 3.0,
}

_WEEKDAYS = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
_MONTHS = ("янв.", "февр.", "мар.", "апр.", "мая", "июн.", "июл.", "авг.", "сент.", "окт.",
           "нояб.", "дек.")


class NetKind(str, Enum):
    NONE = "none"
    ETHERNET = "ethernet"
    WIFI = "wifi"


class MicState(str, Enum):
    ABSENT = "absent"   # нет устройства записи
    OFF = "off"         # есть, но не слушаем
    ON = "on"           # идёт запись (LISTENING)


@dataclass(frozen=True)
class SystemStatus:
    net: NetKind = NetKind.NONE
    net_name: str = ""             # SSID или «Ethernet»
    wifi_signal: int | None = None  # 0..100
    rx_bps: float = 0.0            # байт/с за последнюю секунду
    tx_bps: float = 0.0
    temp_c: float | None = None
    mic_present: bool = False
    mic_live: bool = False         # режим без кнопки: микрофон открыт и звук идёт на сервер
    speech: str = ""


class StatusModel:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._system = SystemStatus()
        self._server_rtt_ms: float | None = None
        self._mic_live = False
        self._speech = ""
        self._speech_until = 0.0

    def set_speech(self, state: object) -> None:
        """Сервер передаёт код, на экран попадают только известные состояния."""
        if not isinstance(state, str) or (state and state not in SPEECH_TTL):
            return
        with self._lock:
            self._speech = state
            self._speech_until = time.monotonic() + SPEECH_TTL.get(state, 0)

    def set_mic_live(self, live: bool) -> None:
        with self._lock:
            self._mic_live = live

    def set_system(self, status: SystemStatus) -> None:
        with self._lock:
            self._system = status

    def update_system(self, **fields) -> None:
        with self._lock:
            self._system = replace(self._system, **fields)

    def set_server_rtt(self, rtt_ms: float | None) -> None:
        with self._lock:
            self._server_rtt_ms = rtt_ms

    def snapshot(self) -> tuple[SystemStatus, float | None]:
        with self._lock:
            speech = self._speech if time.monotonic() < self._speech_until else ""
            return replace(self._system, mic_live=self._mic_live, speech=speech), self._server_rtt_ms


# --- форматирование -----------------------------------------------------------------------

def format_rate(bps: float) -> str:
    """Байт/с -> «0 Б/с», «12 КБ/с», «1,4 МБ/с» (десятичная запятая, как в русской локали)."""
    if bps < 1000:
        return f"{int(bps)} Б/с"
    for unit, div in (("КБ/с", 1e3), ("МБ/с", 1e6), ("ГБ/с", 1e9)):
        value = bps / div
        if value < 1000 or unit == "ГБ/с":
            text = f"{value:.1f}" if value < 10 else f"{value:.0f}"
            return f"{text.replace('.', ',')} {unit}"
    raise AssertionError


def format_clock(t: time.struct_time) -> tuple[str, str]:
    """(дата, время): («пн, 9 нояб.», «22:10»)."""
    return f"{_WEEKDAYS[t.tm_wday]}, {t.tm_mday} {_MONTHS[t.tm_mon - 1]}", f"{t.tm_hour:02d}:{t.tm_min:02d}"


def format_temp(temp_c: float | None) -> str | None:
    """Температура показывается только при перегреве."""
    if temp_c is None or temp_c < TEMP_WARN_C:
        return None
    return f"{temp_c:.0f} °C"


def wifi_bars(signal: int | None) -> int:
    """Уровень сигнала 0..100 -> 0..4 «дуги»."""
    if signal is None:
        return 0
    return 0 if signal < 5 else 1 if signal < 30 else 2 if signal < 55 else 3 if signal < 75 else 4
