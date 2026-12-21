"""Главный графический цикл: забирает снимок из FaceAdapter и рисует готовое лицо.

Классический рендерер и персонаж E получают один и тот же снимок адаптера.
"""

from __future__ import annotations

import logging
import os
import time
from io import BytesIO
from typing import Callable

import pygame

from core.states import AssistantState

from .adapter import FaceAdapter, FaceSnapshot, resolve_caption, resolve_face_emotion
from .robot import LOGICAL_SIZE, MIN_BRIGHTNESS, RobotFace

try:
    import vision
except ModuleNotFoundError as exc:
    if exc.name != "vision":
        raise
    vision = None  # Автономный рендерер без модуля камеры.

log = logging.getLogger(__name__)

CAPTION_BG = (0, 0, 0, 170)
CAPTION_FG = (220, 250, 252)
CAPTION_MAX_LINES = 3
PREVIEW_BORDER = (144, 198, 208)


def kms_mode_from_env() -> tuple[int, int] | None:
    """VASYA_KMS_MODE: "ШxВ" или пусто/"native" — родной режим монитора (самая чёткая картинка;
    1920x1080 на S905 — 30 FPS). Рисуем всегда в разрешении режима, без программного растяжения."""
    raw = os.environ.get("VASYA_KMS_MODE", "").strip().lower()
    try:
        w, h = (int(v) for v in raw.split("x"))
        return w, h
    except ValueError:
        return None


def read_rss_mb() -> float | None:
    try:
        with open("/proc/self/status", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
    except OSError:
        pass
    return None


def wrap_text(text: str, font: "pygame.font.Font", max_width: int,
              max_lines: int = CAPTION_MAX_LINES) -> list[str]:
    lines: list[str] = []
    current = ""
    for word in text.split():
        candidate = f"{current} {word}".strip()
        if font.size(candidate)[0] <= max_width or not current:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        last = lines[-1]
        while last and font.size(last + "…")[0] > max_width:
            last = last[:-1]
        lines[-1] = last.rstrip() + "…"
    return lines


def resolve_display(display: str, windowed: bool) -> str:
    """auto: окно/X11/Wayland — SDL; голая консоль Linux с /dev/dri/card0 — свой KMS-вывод.

    На S905 (meson + lima) кадры SDL KMSDRM через EGL/GBM не видны на HDMI — см. face/kms.py.
    """
    if display not in ("auto", "kms", "sdl"):
        raise ValueError(f"display: auto|kms|sdl, получено {display!r}")
    if display != "auto":
        return display
    if windowed or os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        return "sdl"
    if os.environ.get("SDL_VIDEODRIVER") not in (None, "", "kmsdrm"):
        return "sdl"  # явно выбран другой драйвер SDL (dummy в тестах и т.п.)
    return "kms" if os.path.exists("/dev/dri/card0") else "sdl"


class FaceRunner:
    def __init__(self, adapter: FaceAdapter, *, fps: int = 30, windowed: bool = False,
                 size: tuple[int, int] = (1280, 720), stats_interval: float = 0.0,
                 max_frames: int | None = None,
                 on_frame: Callable[[int], None] | None = None,
                 display: str = "auto", status=None, server_tracking: bool = False,
                 on_key: Callable[[str], None] | None = None,
                 character: bool = False, calm: bool = False,
                 gestures: bool = True, effects: bool = True) -> None:
        self.adapter = adapter
        self.character = character
        self.calm = calm
        self.gestures = gestures
        self.effects = effects and not calm
        self._renderer = None
        self.on_key = on_key  # имя клавиши pygame ("space"…) — только при выводе через SDL
        self.status = status  # statusbar.StatusModel или None — без статусной строки
        self.server_tracking = server_tracking
        self._status_bar = None
        self.display = resolve_display(display, windowed)
        self._kms = None  # face.kms.KmsDisplay при display == "kms"
        self._kms_out: pygame.Surface | None = None
        self.fps = max(5, fps)
        self.windowed = windowed
        self.size = size
        self.stats_interval = stats_interval
        self.max_frames = max_frames
        self.on_frame = on_frame
        self._applied_emotion: str | None = None
        self._caption_key: tuple | None = None
        self._caption_surface: pygame.Surface | None = None
        self._preview_frame: bytes | None = None
        self._preview_key: tuple[int, int] | None = None
        self._preview_surface: pygame.Surface | None = None

    def _open_screen(self) -> pygame.Surface:
        if self.display == "kms":
            return self._open_kms()
        pygame.display.init()
        pygame.font.init()
        pygame.display.set_caption("Вася")
        if self.windowed:
            return pygame.display.set_mode(self.size, pygame.RESIZABLE)
        # Рисуем в логическом 1280x720, растягивает GPU (SDL renderer). Программный
        # smoothscale до 1920x1080 на S905 стоит ~100 мс/кадр (9 FPS), SCALED — ~1 мс.
        try:
            screen = pygame.display.set_mode(LOGICAL_SIZE, pygame.FULLSCREEN | pygame.SCALED)
        except pygame.error as exc:
            log.warning("SCALED недоступен (%s), программное масштабирование", exc)
            screen = pygame.display.set_mode((0, 0), pygame.FULLSCREEN)
        pygame.mouse.set_visible(False)
        return screen

    def _open_kms(self) -> pygame.Surface:
        # pygame без видеовывода: рисуем в память, показываем через DRM dumb buffers.
        os.environ["SDL_VIDEODRIVER"] = "dummy"
        pygame.display.init()
        pygame.font.init()
        pygame.display.set_mode((1, 1))
        from .kms import KmsDisplay
        self._kms = KmsDisplay(kms_mode_from_env())
        # Рисуем сразу в разрешении режима: лицо и строка сами подстраиваются под размер, а
        # программное растяжение 1280x720 -> 1920x1080 давало мыльную/рваную картинку.
        self._kms_out = pygame.Surface(self._kms.size, 0, 32)
        return self._kms_out

    def _present(self) -> None:
        if self._kms is None:
            pygame.display.flip()
            return
        self._kms.present(self._kms_out)

    def _bar(self):
        if self._status_bar is None:
            from statusbar.render import StatusBar
            self._status_bar = StatusBar()
        return self._status_bar

    def _face_area(self, screen: pygame.Surface) -> pygame.Surface:
        """Лицо — под статусной строкой: рендерер сам впишет 16:9 в эту область (≈95 %)."""
        if self.status is None:
            return screen
        bar_h = self._bar().height(screen.get_height())
        return screen.subsurface((0, bar_h, screen.get_width(), screen.get_height() - bar_h))

    def _draw_status(self, screen: pygame.Surface, snap: FaceSnapshot,
                     camera_ready: bool | None, person: bool) -> None:
        if self.status is None:
            return
        from statusbar.render import CameraState, build_content
        bar = self._bar()
        # полоса над лицом рендерером не перерисовывается — очищаем, иначе полупрозрачный фон копится
        screen.fill((0, 0, 0), (0, 0, screen.get_width(), bar.height(screen.get_height())))
        system, rtt = self.status.snapshot()
        camera = None
        if camera_ready is not None:
            camera = CameraState.READY if camera_ready else CameraState.OFFLINE
            if person:
                camera = CameraState.TRACKING
        bar.draw(screen, build_content(system, rtt, snap.state, self.server_tracking,
                                       time.localtime(), muted=snap.muted, camera=camera))
        self._dim(screen, snap.brightness,
                  (0, 0, screen.get_width(), bar.height(screen.get_height())))

    @staticmethod
    def _dim(surf: pygame.Surface, brightness: int, rect=None) -> None:
        """Яркость 0..100 -> умножение RGB (не темнее MIN_BRIGHTNESS). Только для небольших
        областей (статусная строка): весь кадр 1080p так стоит ~140 мс на S905 — лицо
        затемняется заранее в RobotFace.set_brightness."""
        if brightness >= 100:
            return
        v = round(255 * max(MIN_BRIGHTNESS, brightness) / 100)
        surf.fill((v, v, v), rect, special_flags=pygame.BLEND_RGB_MULT)

    def _apply(self, face: RobotFace, snap: FaceSnapshot, now: float) -> None:
        name = resolve_face_emotion(snap, now)
        if name != self._applied_emotion:
            face.set_emotion(name)
            self._applied_emotion = name
        if snap.state is AssistantState.SPEAKING:
            face.set_mouth_level(snap.mouth_level)
        if snap.state is AssistantState.LISTENING:
            face.set_listening_level(max(0.25, snap.mouth_level))
        if snap.blink:
            face.blink()
        face.set_brightness(snap.brightness)

    def _draw_preview(self, area: pygame.Surface, frame: bytes | None, brightness: int,
                      *, waiting: bool = False) -> None:
        if not isinstance(frame, bytes) and not waiting:
            self._preview_frame = self._preview_surface = None
            self._preview_key = None
            return
        # Кадр 4:3 занимает не более 1/5 ширины и 1/4 высоты области лица.
        w, h = area.get_size()
        unit = max(1, min(80, w // 20, h // 12))
        key = unit, brightness
        if frame is not self._preview_frame or key != self._preview_key:
            self._preview_frame, self._preview_key = frame, key
            self._preview_surface = None
            width, height = unit * 4, unit * 3
            border = 2 if unit >= 64 else 1
            tile = pygame.Surface((width + 2 * border, height + 2 * border))
            tile.fill(PREVIEW_BORDER)
            if frame is None:
                tile.fill((11, 22, 32), (border, border, width, height))
                font = pygame.font.Font(None, max(14, unit // 3))
                label = font.render("Жду кадр", True, PREVIEW_BORDER)
                tile.blit(label, label.get_rect(center=tile.get_rect().center))
            else:
                try:
                    image = pygame.image.load(BytesIO(frame), "camera.jpg")
                except (pygame.error, ValueError):
                    return
                tile.blit(pygame.transform.scale(image, (width, height)), (border, border))
            self._dim(tile, brightness)
            self._preview_surface = tile
        if self._preview_surface is not None:
            margin = max(4, min(w, h) // 64)
            area.blit(self._preview_surface, (margin, margin))

    def _draw_caption(self, screen: pygame.Surface, caption: str | None,
                      brightness: int = 100) -> None:
        key = (caption, screen.get_size(), brightness)
        if key != self._caption_key:
            self._caption_key = key
            self._caption_surface = self._render_caption(screen.get_size(), caption)
            if self._caption_surface is not None:
                self._dim(self._caption_surface, brightness)
        if self._caption_surface is not None:
            sw, sh = screen.get_size()
            surf = self._caption_surface
            screen.blit(surf, ((sw - surf.get_width()) // 2, sh - surf.get_height() - sh // 30))

    @staticmethod
    def _render_caption(screen_size: tuple[int, int], caption: str | None) -> pygame.Surface | None:
        if not caption:
            return None
        sw, sh = screen_size
        font = pygame.font.Font(None, max(18, sh // 18))
        max_width = int(sw * 0.86)
        lines = wrap_text(caption, font, max_width)
        rendered = [font.render(line, True, CAPTION_FG) for line in lines]
        pad = max(6, sh // 90)
        width = max(r.get_width() for r in rendered) + pad * 4
        height = sum(r.get_height() for r in rendered) + pad * 2
        surf = pygame.Surface((width, height), pygame.SRCALPHA)
        pygame.draw.rect(surf, CAPTION_BG, surf.get_rect(), border_radius=pad * 2)
        y = pad
        for r in rendered:
            surf.blit(r, ((width - r.get_width()) // 2, y))
            y += r.get_height()
        return surf

    def draw_frame(self, screen: pygame.Surface, snap: FaceSnapshot, now: float, dt: float) -> None:
        """Общий путь для реального дисплея, демозаписи и покадровых тестов."""
        area = self._face_area(screen)
        sample = vision.sample() if vision is not None else None
        camera_ready, target = sample if sample is not None else (None, None)
        if not camera_ready:
            target = None
        if self.character:
            if self._renderer is None:
                from .character import Actor
                from .motion import Motion
                self._motion = Motion(calm=self.calm, gestures=self.gestures)
                self._renderer = Actor(effects=self.effects)
            self._renderer.paint(area, self._motion.sample(snap, now, target=target), snap.brightness)
        else:
            if self._renderer is None:
                self._renderer = RobotFace(area)
            face = self._renderer
            face.screen = area
            self._apply(face, snap, now)
            face.draw(dt)
        frame = vision.preview() if vision is not None else None
        self._draw_preview(area, frame, snap.brightness,
                           waiting=frame is None and vision is not None and vision.preview_enabled() is True)
        self._draw_caption(screen, resolve_caption(snap), snap.brightness)
        self._draw_status(screen, snap, camera_ready, target is not None)

    def run(self) -> int:
        screen = self._open_screen()
        clock = pygame.time.Clock()
        self._renderer = None
        self._applied_emotion = None
        frames = 0
        stats_started = time.monotonic()
        stats_frames = 0
        frame_times = []
        draw_time = present_time = 0.0
        last_present = stats_started
        log.info("Лицо запущено: экран %sx%s, вывод %s, цель %d FPS", *screen.get_size(),
                 "KMS" if self._kms else pygame.display.get_driver(), self.fps)
        try:
            while True:
                dt = min(clock.tick(self.fps) / 1000.0, 0.1)
                for event in pygame.event.get():
                    if event.type == pygame.QUIT or (
                            event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE):
                        self.adapter.close()
                    elif event.type == pygame.KEYDOWN and self.on_key is not None:
                        self.on_key(pygame.key.name(event.key))
                    elif event.type == pygame.VIDEORESIZE and self.windowed:
                        screen = pygame.display.get_surface()
                snap = self.adapter.snapshot()
                if snap.closed:
                    break
                now_start = time.monotonic()
                self.draw_frame(screen, snap, now_start, dt)
                drawn = time.monotonic()
                self._present()

                frames += 1
                stats_frames += 1
                now = time.monotonic()
                if self.stats_interval:
                    draw_time += drawn - now_start
                    present_time += now - drawn
                    frame_times.append((now - last_present) * 1000)
                    last_present = now
                if self.on_frame:
                    self.on_frame(frames)
                if self.stats_interval and now - stats_started >= self.stats_interval:
                    rss = read_rss_mb()
                    frame_times.sort()
                    log.info("FPS %.1f, p95 %.1f мс, худший кадр %.0f мс, RSS %s МБ, "
                             "отрисовка %.1f мс, вывод %.1f мс",
                             stats_frames / (now - stats_started), frame_times[(95 * stats_frames - 1) // 100],
                             frame_times[-1],
                             f"{rss:.0f}" if rss else "?",
                             1000 * draw_time / stats_frames, 1000 * present_time / stats_frames)
                    draw_time = present_time = 0.0
                    stats_started, stats_frames = now, 0
                    frame_times.clear()
                if self.max_frames and frames >= self.max_frames:
                    break
        finally:
            if self._kms is not None:
                self._kms.close()
                self._kms = None
            pygame.quit()
        log.info("Лицо остановлено, кадров: %d", frames)
        return frames
