"""Отрисовка статусной строки (в стиле Android) поверх лица.

Слева: имя робота, связь с сервером (облако + задержка), микрофон и активная камера.
В центре: этап диалога или причина пропуска реплики.
Справа: трафик ↓↑, сеть (провод / дуги Wi-Fi) + имя, температура (только при перегреве), дата и время.
Значки рисуются примитивами pygame — не зависят от наличия иконочных шрифтов на приставке.
Поверхность перерисовывается только при изменении содержимого, иначе — один blit за кадр.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from enum import Enum

import pygame

from core.states import AssistantState

from .model import (ROBOT_NAME, MicState, NetKind, SystemStatus, format_clock, format_rate,
                    format_temp, wifi_bars)

BG = (0, 0, 0, 150)
FG = (220, 250, 252)
DIM = (120, 140, 145)
NAME = (110, 225, 255)
GREEN = (90, 220, 120)
YELLOW = (240, 200, 70)
RED = (240, 85, 80)
VIOLET = (195, 165, 255)

SPEECH_LABELS = {
    "hearing": ("Слышит речь", GREEN),
    "recognizing": ("Распознаёт", NAME),
    "checking": ("Проверяет голос", YELLOW),
    "no_wake": ("Не услышал имя", YELLOW),
    "unclear": ("Не разобрал речь", YELLOW),
    "other_voice": ("Голос не совпал", YELLOW),
    "asr_error": ("Ошибка распознавания", RED),
}


def activity(system: SystemStatus, state: AssistantState, muted: bool) -> tuple[str, tuple[int, int, int]]:
    S = AssistantState
    if state is S.OFFLINE:
        return "Нет связи", RED
    if state is S.CONNECTING:
        return "Подключается", YELLOW
    if state is S.ERROR:
        return "Ошибка", RED
    if state is S.STOPPING:
        return "Выключается", DIM
    if muted:
        return "Микрофон выключен", YELLOW
    if state is S.THINKING:
        return "Думает", NAME
    # При tts.start старый статус очищается. Следующая фраза может прийти,
    # пока проигрыватель заканчивает предыдущий ответ.
    if system.speech in SPEECH_LABELS:
        return SPEECH_LABELS[system.speech]
    if state is S.SPEAKING:
        return "Говорит", VIOLET
    if state is S.LISTENING:
        return "Слушает", GREEN
    if system.mic_live:
        return "Ждёт «Вася»", FG
    return ("Готов", FG) if system.mic_present else ("Нет микрофона", RED)


class ServerLink:
    UNKNOWN = "unknown"   # клиента сервера нет (demo/stress)
    ONLINE = "online"
    CONNECTING = "connecting"
    OFFLINE = "offline"


class CameraState(Enum):
    READY = "ready"
    TRACKING = "tracking"
    OFFLINE = "offline"


def server_link(state: AssistantState, tracking: bool) -> str:
    if not tracking:
        return ServerLink.UNKNOWN
    if state is AssistantState.OFFLINE:
        return ServerLink.OFFLINE
    if state is AssistantState.CONNECTING:
        return ServerLink.CONNECTING
    return ServerLink.ONLINE


def mic_state(system: SystemStatus, state: AssistantState) -> MicState:
    if system.mic_live:
        return MicState.ON                     # режим без кнопки: пользователь видит, что его слушают
    if not system.mic_present:
        return MicState.ABSENT
    return MicState.ON if state is AssistantState.LISTENING else MicState.OFF


@dataclass(frozen=True)
class BarContent:
    link: str
    rtt_ms: int | None
    mic: MicState
    rx: str
    tx: str
    net: NetKind
    net_name: str
    bars: int
    temp: str | None
    date: str
    clock: str
    activity: tuple[str, tuple[int, int, int]] | None = None
    camera: CameraState | None = None


def build_content(system: SystemStatus, rtt_ms: float | None, state: AssistantState,
                  tracking: bool, now: time.struct_time, *, muted: bool = False,
                  camera: CameraState | None = None) -> BarContent:
    date, clock = format_clock(now)
    link = server_link(state, tracking)
    return BarContent(
        link=link, rtt_ms=round(rtt_ms) if rtt_ms is not None and link == ServerLink.ONLINE else None,
        mic=MicState.OFF if muted else mic_state(system, state),
        rx=format_rate(system.rx_bps), tx=format_rate(system.tx_bps),
        net=system.net, net_name=system.net_name[:24], bars=wifi_bars(system.wifi_signal),
        temp=format_temp(system.temp_c), date=date, clock=clock,
        activity=activity(system, state, muted) if tracking else None, camera=camera)


class StatusBar:
    def __init__(self) -> None:
        self._key: tuple[BarContent, tuple[int, int]] | None = None
        self._surface: pygame.Surface | None = None
        self._fonts: dict[int, pygame.font.Font] = {}

    def height(self, screen_h: int) -> int:
        return max(24, screen_h // 20)

    def draw(self, screen: pygame.Surface, content: BarContent) -> None:
        key = (content, screen.get_size())
        if key != self._key:
            self._key = key
            self._surface = self._render(screen.get_width(), self.height(screen.get_height()), content)
        screen.blit(self._surface, (0, 0))

    # --- отрисовка ----------------------------------------------------------------------------

    def _font(self, size: int) -> pygame.font.Font:
        if size not in self._fonts:
            self._fonts[size] = pygame.font.Font(None, size)
        return self._fonts[size]

    def _render(self, width: int, h: int, c: BarContent) -> pygame.Surface:
        surf = pygame.Surface((width, h), pygame.SRCALPHA)
        surf.fill(BG)
        font = self._font(int(h * 0.72))
        name_font = self._font(int(h * 0.82))
        icon = int(h * 0.62)
        pad = h // 2
        gap = h // 3
        cy = h // 2

        def text(s: str, color, f=font) -> pygame.Surface:
            return f.render(s, True, color)

        # На узком экране сначала убираем трафик и длинное имя сети.
        left = self._left_items(c, text, name_font, icon)
        right = self._right_items(c, text, icon)
        badge = self._badge(c, h) if c.activity else None
        if badge is not None:
            def fits() -> bool:
                return (2 * pad + badge.get_width()
                        + sum(s.get_width() + gap for s in left + right) <= width)

            if not fits():
                right = right[2:]
            if not fits():
                right = right[1:]
            if not fits():
                right[-1] = text(c.clock, FG)
            if not fits():
                left = left[-1:]
            if not fits():
                right = []
            if not fits():
                left = []
        # слева направо
        x = pad
        for item in left:
            surf.blit(item, (x, cy - item.get_height() // 2))
            x += item.get_width() + gap
        start = x
        # справа налево
        x = width - pad
        for item in reversed(right):
            x -= item.get_width()
            surf.blit(item, (x, cy - item.get_height() // 2))
            x -= gap
        if badge is not None:
            if badge.get_width() > x - start:
                badge = pygame.transform.smoothscale_by(badge, max(1, x - start) / badge.get_width())
            pos = max(start, min((width - badge.get_width()) // 2, x - badge.get_width()))
            surf.blit(badge, (pos, cy - badge.get_height() // 2))
        return surf

    def _badge(self, c: BarContent, h: int) -> pygame.Surface:
        label, color = c.activity
        glyphs = self._font(int(h * 0.83)).render(label, True, color)
        badge = pygame.Surface((glyphs.get_width() + h, int(h * 0.87)), pygame.SRCALPHA)
        cy = badge.get_height() // 2
        pygame.draw.rect(badge, (*color, 34), badge.get_rect(), border_radius=cy)
        pygame.draw.circle(badge, color, (h // 3, cy), max(2, h // 11))
        badge.blit(glyphs, (h * 3 // 5, cy - glyphs.get_height() // 2))
        return badge

    def _left_items(self, c: BarContent, text, name_font, icon: int) -> list[pygame.Surface]:
        items = [text(ROBOT_NAME, NAME, name_font)]
        color = {ServerLink.ONLINE: GREEN, ServerLink.CONNECTING: YELLOW,
                 ServerLink.OFFLINE: RED}.get(c.link, DIM)
        cloud = _cloud(icon, color, crossed=c.link == ServerLink.OFFLINE)
        if c.rtt_ms is not None:
            items.append(_row([cloud, text(f"{c.rtt_ms} мс", FG)], icon // 4))
        else:
            items.append(cloud)
        mic = _mic(icon, c.mic)
        items.append(mic if c.camera is None else _row([mic, _camera(icon, c.camera)], icon // 3))
        return items

    def _right_items(self, c: BarContent, text, icon: int) -> list[pygame.Surface]:
        items = [_row([_arrow(icon // 2, down=True), text(c.rx, FG)], icon // 5),
                 _row([_arrow(icon // 2, down=False), text(c.tx, FG)], icon // 5)]
        if c.net is NetKind.ETHERNET:
            net_icon = _ethernet(icon, FG)
        else:
            net_icon = _wifi(icon, c.bars, connected=c.net is NetKind.WIFI)
        name = c.net_name if c.net is not NetKind.NONE else "Нет сети"
        items.append(_row([net_icon, text(name, FG if c.net is not NetKind.NONE else RED)], icon // 4))
        if c.temp:
            items.append(text(c.temp, RED))
        items.append(_row([text(c.date, DIM), text(c.clock, FG)], icon // 3))
        return items


# --- значки -------------------------------------------------------------------------------------

def _row(parts: list[pygame.Surface], gap: int) -> pygame.Surface:
    w = sum(p.get_width() for p in parts) + gap * (len(parts) - 1)
    h = max(p.get_height() for p in parts)
    out = pygame.Surface((w, h), pygame.SRCALPHA)
    x = 0
    for p in parts:
        out.blit(p, (x, (h - p.get_height()) // 2))
        x += p.get_width() + gap
    return out


def _wifi(size: int, bars: int, connected: bool) -> pygame.Surface:
    s = pygame.Surface((size, size), pygame.SRCALPHA)
    cx, cy = size // 2, int(size * 0.92)
    lw = max(2, size // 9)
    for i in range(1, 4):  # три дуги + точка; горят по уровню сигнала
        r = int(size * (0.25 + 0.24 * i))
        color = FG if connected and bars > i else DIM
        rect = pygame.Rect(cx - r, cy - r, 2 * r, 2 * r)
        pygame.draw.arc(s, color, rect, 0.785, 2.356, lw)
    pygame.draw.circle(s, FG if connected and bars > 0 else DIM, (cx, cy - lw), lw + 1)
    if not connected:
        pygame.draw.line(s, RED, (size * 0.62, size * 0.55), (size * 0.95, size * 0.88), lw)
        pygame.draw.line(s, RED, (size * 0.95, size * 0.55), (size * 0.62, size * 0.88), lw)
    return s


def _ethernet(size: int, color) -> pygame.Surface:
    s = pygame.Surface((size, size), pygame.SRCALPHA)
    lw = max(2, size // 10)
    u = size // 4
    # три узла, соединённые шиной (как «сетевой» значок)
    top = pygame.Rect(size // 2 - u // 2 - 1, 1, u + 2, u + 2)
    pygame.draw.rect(s, color, top, lw)
    bus_y = size // 2
    pygame.draw.line(s, color, (size // 2, top.bottom), (size // 2, bus_y), lw)
    pygame.draw.line(s, color, (u // 2 + 1, bus_y), (size - u // 2 - 2, bus_y), lw)
    for x in (u // 2 + 1, size - u // 2 - 2):
        pygame.draw.line(s, color, (x, bus_y), (x, size - u - 3), lw)
        pygame.draw.rect(s, color, pygame.Rect(x - u // 2 - 1, size - u - 3, u + 2, u + 2), lw)
    return s


def _cloud(size: int, color, crossed: bool) -> pygame.Surface:
    w = int(size * 1.35)
    s = pygame.Surface((w, size), pygame.SRCALPHA)
    base = int(size * 0.78)
    pygame.draw.circle(s, color, (int(w * 0.30), int(size * 0.55)), int(size * 0.23))
    pygame.draw.circle(s, color, (int(w * 0.55), int(size * 0.42)), int(size * 0.31))
    pygame.draw.circle(s, color, (int(w * 0.77), int(size * 0.58)), int(size * 0.20))
    pygame.draw.rect(s, color, pygame.Rect(int(w * 0.30), int(size * 0.55), int(w * 0.47),
                                           base - int(size * 0.55)))
    if crossed:
        lw = max(2, size // 9)
        pygame.draw.line(s, (20, 20, 20), (w * 0.15, size * 0.1), (w * 0.85, size * 0.95), lw + 2)
        pygame.draw.line(s, FG, (w * 0.15, size * 0.1), (w * 0.85, size * 0.95), lw)
    return s


def _camera(size: int, state: CameraState) -> pygame.Surface:
    s = pygame.Surface((size, size), pygame.SRCALPHA)
    color = {CameraState.READY: NAME, CameraState.TRACKING: GREEN, CameraState.OFFLINE: DIM}[state]
    lw = max(2, size // 10)
    cy = size // 2
    pygame.draw.rect(s, color, (0, size // 5, size, size * 7 // 10), lw, border_radius=lw)
    pygame.draw.rect(s, color, (size // 3, size // 10, size // 3, size // 5))
    pygame.draw.circle(s, color, (cy, cy + 1), size // 5, lw)
    if state is CameraState.OFFLINE:
        pygame.draw.line(s, YELLOW, (1, 1), (size - 2, size - 2), lw)
    return s


def _mic(size: int, state: MicState) -> pygame.Surface:
    s = pygame.Surface((size, size), pygame.SRCALPHA)
    color = {MicState.ON: GREEN, MicState.OFF: FG, MicState.ABSENT: DIM}[state]
    lw = max(2, size // 10)
    cw = int(size * 0.34)
    capsule = pygame.Rect(size // 2 - cw // 2, 1, cw, int(size * 0.58))
    pygame.draw.rect(s, color, capsule, border_radius=cw // 2)
    arc = pygame.Rect(int(size * 0.2), int(size * 0.2), int(size * 0.6), int(size * 0.55))
    pygame.draw.arc(s, color, arc, 3.3, 6.12, lw)
    pygame.draw.line(s, color, (size // 2, arc.bottom), (size // 2, size - lw), lw)
    pygame.draw.line(s, color, (size * 0.32, size - lw), (size * 0.68, size - lw), lw)
    if state is MicState.ABSENT:
        pygame.draw.line(s, RED, (size * 0.12, size * 0.1), (size * 0.88, size * 0.92), lw)
    return s


def _arrow(size: int, down: bool) -> pygame.Surface:
    s = pygame.Surface((size, size), pygame.SRCALPHA)
    if down:
        pts = [(0, size * 0.3), (size, size * 0.3), (size / 2, size)]
    else:
        pts = [(0, size * 0.7), (size, size * 0.7), (size / 2, 0)]
    pygame.draw.polygon(s, DIM, pts)
    return s
