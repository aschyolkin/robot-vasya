"""Вывод кадра напрямую через DRM/KMS (dumb buffers + page flip), без GPU, EGL и Mesa.

Зачем: на S905 (meson-drm + lima) кадры SDL/KMSDRM, отрисованные через GBM/EGL на lima, на HDMI
не видны — экран чёрный, хотя DRM считает их выведенными (диагностика 2026-11-09). Dumb buffers
meson показывает корректно. Лицо рисуется pygame в обычную поверхность (SDL «dummy»), затем
один memcpy в задний буфер и page flip по vsync.

Только стандартная библиотека (ctypes/fcntl/mmap) + pygame. Linux, 64-битные ioctl.
"""

from __future__ import annotations

import ctypes as C
import errno
import fcntl
import logging
import mmap
import os
import select

import pygame

log = logging.getLogger(__name__)

DRM_MODE_PAGE_FLIP_EVENT = 0x01
DRM_EVENT_FLIP_COMPLETE = 0x02
DRM_MODE_CONNECTED = 1
DRM_MODE_TYPE_PREFERRED = 1 << 3


def _iowr(nr: int, size: int) -> int:
    return (3 << 30) | (size << 16) | (0x64 << 8) | nr


class ModeInfo(C.Structure):
    _fields_ = [("clock", C.c_uint32)] + [(n, C.c_uint16) for n in (
        "hdisplay", "hsync_start", "hsync_end", "htotal", "hskew",
        "vdisplay", "vsync_start", "vsync_end", "vtotal", "vscan")] + [
        ("vrefresh", C.c_uint32), ("flags", C.c_uint32), ("type", C.c_uint32),
        ("name", C.c_char * 32)]


class _CardRes(C.Structure):
    _fields_ = [(n, C.c_uint64) for n in ("fb", "crtc", "conn", "enc")] + [
        (n, C.c_uint32) for n in ("n_fb", "n_crtc", "n_conn", "n_enc",
                                  "minw", "maxw", "minh", "maxh")]


class _GetConn(C.Structure):
    _fields_ = [(n, C.c_uint64) for n in ("encoders", "modes", "props", "prop_values")] + [
        (n, C.c_uint32) for n in ("n_modes", "n_props", "n_enc", "encoder_id", "connector_id",
                                  "type", "type_id", "connection", "mm_w", "mm_h",
                                  "subpixel", "pad")]


class _GetEnc(C.Structure):
    _fields_ = [(n, C.c_uint32) for n in ("encoder_id", "type", "crtc_id", "possible_crtcs",
                                          "possible_clones")]


class _CreateDumb(C.Structure):
    _fields_ = [(n, C.c_uint32) for n in ("height", "width", "bpp", "flags", "handle", "pitch")] + [
        ("size", C.c_uint64)]


class _MapDumb(C.Structure):
    _fields_ = [("handle", C.c_uint32), ("pad", C.c_uint32), ("offset", C.c_uint64)]


class _DestroyDumb(C.Structure):
    _fields_ = [("handle", C.c_uint32)]


class _AddFb(C.Structure):
    _fields_ = [(n, C.c_uint32) for n in ("fb_id", "width", "height", "pitch", "bpp", "depth",
                                          "handle")]


class _Crtc(C.Structure):
    _fields_ = [("conns", C.c_uint64)] + [(n, C.c_uint32) for n in (
        "n_conns", "crtc_id", "fb_id", "x", "y", "gamma", "mode_valid")] + [("mode", ModeInfo)]


class _PageFlip(C.Structure):
    _fields_ = [(n, C.c_uint32) for n in ("crtc_id", "fb_id", "flags", "reserved")] + [
        ("user_data", C.c_uint64)]


_GETRESOURCES, _GETCRTC, _SETCRTC = 0xA0, 0xA1, 0xA2
_GETENCODER, _GETCONNECTOR = 0xA6, 0xA7
_ADDFB, _RMFB, _PAGE_FLIP = 0xAE, 0xAF, 0xB0
_CREATE_DUMB, _MAP_DUMB, _DESTROY_DUMB = 0xB2, 0xB3, 0xB4


class KmsError(RuntimeError):
    pass


class _Buffer:
    def __init__(self, fd: int, width: int, height: int) -> None:
        d = _CreateDumb(height=height, width=width, bpp=32)
        _ioctl(fd, _CREATE_DUMB, d)
        self.handle, self.pitch, self.size = d.handle, d.pitch, d.size
        fb = _AddFb(width=width, height=height, pitch=d.pitch, bpp=32, depth=24, handle=d.handle)
        _ioctl(fd, _ADDFB, fb)
        self.fb_id = fb.fb_id
        m = _MapDumb(handle=d.handle)
        _ioctl(fd, _MAP_DUMB, m)
        self.map = mmap.mmap(fd, d.size, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE,
                             offset=m.offset)
        self.width, self.height = width, height

    def write(self, frame: pygame.Surface) -> None:
        """Скопировать кадр (32 бит, XRGB) в буфер. Чтения из буфера нет — он некэшируемый."""
        src = memoryview(frame.get_buffer())
        row = self.width * 4
        if frame.get_pitch() == self.pitch == row:
            self.map[:len(src)] = src
            return
        sp = frame.get_pitch()
        for y in range(self.height):
            self.map[y * self.pitch:y * self.pitch + row] = src[y * sp:y * sp + row]

    def destroy(self, fd: int) -> None:
        self.map.close()
        for nr, arg in ((_RMFB, C.c_uint32(self.fb_id)), (_DESTROY_DUMB, _DestroyDumb(self.handle))):
            try:
                _ioctl(fd, nr, arg)
            except OSError:
                pass


def _ioctl(fd: int, nr: int, arg) -> None:
    fcntl.ioctl(fd, _iowr(nr, C.sizeof(arg)), arg, True)


class KmsDisplay:
    """Двойная буферизация на первом подключённом коннекторе."""

    def __init__(self, size: tuple[int, int] | None = (1280, 720),
                 device: str = "/dev/dri/card0") -> None:
        """size=None — родной (preferred) режим монитора."""
        self.fd = os.open(device, os.O_RDWR | os.O_CLOEXEC)
        try:
            self._setup(size)
        except Exception:
            os.close(self.fd)
            raise

    def _setup(self, want: tuple[int, int] | None) -> None:
        fd = self.fd
        res = _CardRes()
        _ioctl(fd, _GETRESOURCES, res)
        conns = (C.c_uint32 * res.n_conn)()
        crtcs = (C.c_uint32 * res.n_crtc)()
        res2 = _CardRes(conn=C.addressof(conns), crtc=C.addressof(crtcs),
                        n_conn=res.n_conn, n_crtc=res.n_crtc)
        _ioctl(fd, _GETRESOURCES, res2)
        for conn_id in conns:
            gc = _GetConn(connector_id=conn_id)
            _ioctl(fd, _GETCONNECTOR, gc)
            if gc.connection != DRM_MODE_CONNECTED or gc.n_modes == 0:
                continue
            modes = (ModeInfo * gc.n_modes)()
            encs = (C.c_uint32 * max(1, gc.n_enc))()
            gc2 = _GetConn(connector_id=conn_id, modes=C.addressof(modes), n_modes=gc.n_modes,
                           encoders=C.addressof(encs), n_enc=gc.n_enc)
            _ioctl(fd, _GETCONNECTOR, gc2)
            break
        else:
            raise KmsError("нет подключённого монитора")
        self.connector_id = conn_id
        self.crtc_id = self._pick_crtc(encs, gc2.n_enc, crtcs)
        self.mode = self._pick_mode(list(modes), want)
        self.size = (self.mode.hdisplay, self.mode.vdisplay)
        self.mm_size = (gc2.mm_w, gc2.mm_h)
        self.buffers = [_Buffer(fd, *self.size) for _ in range(2)]
        self.front = 0
        self._flip_pending = False
        conn = (C.c_uint32 * 1)(self.connector_id)
        self._conn = conn
        _ioctl(fd, _SETCRTC, _Crtc(conns=C.addressof(conn), n_conns=1, crtc_id=self.crtc_id,
                                   fb_id=self.buffers[0].fb_id, mode_valid=1, mode=self.mode))
        log.info("KMS: %s@%d Гц, коннектор %d, crtc %d, монитор %dx%d мм",
                 self.mode.name.decode(errors="replace"), self.mode.vrefresh,
                 self.connector_id, self.crtc_id, *self.mm_size)

    def _pick_crtc(self, encs, n_enc: int, crtcs) -> int:
        for i in range(n_enc):
            enc = _GetEnc(encoder_id=encs[i])
            _ioctl(self.fd, _GETENCODER, enc)
            if enc.crtc_id:
                return enc.crtc_id
            for j, crtc_id in enumerate(crtcs):
                if enc.possible_crtcs & (1 << j):
                    return crtc_id
        raise KmsError("нет CRTC для монитора")

    @staticmethod
    def _pick_mode(modes: list[ModeInfo], want: tuple[int, int] | None) -> ModeInfo:
        preferred = [m for m in modes if m.type & DRM_MODE_TYPE_PREFERRED]
        if want is None:
            return preferred[0] if preferred else modes[0]
        exact = [m for m in modes if (m.hdisplay, m.vdisplay) == want]
        if exact:
            return max(exact, key=lambda m: (m.vrefresh == 60, m.vrefresh, m.clock))
        mode = preferred[0] if preferred else modes[0]
        log.warning("KMS: режима %dx%d нет, используется %dx%d (рисуем в этом разрешении)",
                    *want, mode.hdisplay, mode.vdisplay)
        return mode

    def _wait_flip(self, timeout: float = 0.1) -> None:
        if not self._flip_pending:
            return
        r, _, _ = select.select([self.fd], [], [], timeout)
        if r:
            os.read(self.fd, 4096)  # событие(я) flip complete
        else:
            log.debug("KMS: нет события page flip за %.0f мс", timeout * 1000)
        self._flip_pending = False

    def present(self, frame: pygame.Surface) -> None:
        """Показать кадр: размер self.size, 32 бит (Surface(...).convert() на 32-битном дисплее
        или Surface(size, 0, 32)). Копия в задний буфер + page flip по vsync."""
        if frame.get_size() != self.size or frame.get_bytesize() != 4:
            raise ValueError("кадр должен быть %dx%d, 32 бит" % self.size)
        self._wait_flip()
        back = self.buffers[1 - self.front]
        back.write(frame)
        flip = _PageFlip(crtc_id=self.crtc_id, fb_id=back.fb_id, flags=DRM_MODE_PAGE_FLIP_EVENT)
        try:
            _ioctl(self.fd, _PAGE_FLIP, flip)
            self._flip_pending = True
        except OSError as exc:
            if exc.errno != errno.EBUSY:
                raise
            return  # предыдущий flip ещё не завершён — кадр пропущен
        self.front = 1 - self.front

    def close(self) -> None:
        if self.fd < 0:
            return
        self._wait_flip()
        for b in self.buffers:
            b.destroy(self.fd)
        os.close(self.fd)  # ядро вернёт консоль (fbdev restore)
        self.fd = -1
