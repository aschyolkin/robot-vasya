"""Фоновый сбор системных данных для статусной строки (Linux sysfs/procfs + nmcli).

Раз в секунду: активный интерфейс, трафик, температура, наличие микрофона. Раз в 5 с — имя
Wi-Fi сети и сигнал через nmcli (с таймаутом; если nmcli нет — сигнал из /proc/net/wireless).
Ошибки чтения не роняют поток: поле просто остаётся пустым.
"""

from __future__ import annotations

import logging
import subprocess
import threading
import time
from pathlib import Path

from .model import NetKind, StatusModel, SystemStatus

log = logging.getLogger(__name__)

NMCLI_TIMEOUT_S = 2.0
WIFI_POLL_S = 5.0


def parse_nmcli_wifi(output: str) -> tuple[str, int | None] | None:
    """Строки `nmcli -t -f ACTIVE,SIGNAL,SSID dev wifi` -> (SSID, сигнал) активной сети."""
    for line in output.splitlines():
        # -t экранирует ':' в полях как '\\:'; SSID — последнее поле, сплитим не больше двух раз
        parts = line.replace("\\:", "\0").split(":", 2)
        if len(parts) == 3 and parts[0] == "yes":
            ssid = parts[2].replace("\0", ":").replace("\\\\", "\\")
            try:
                signal = max(0, min(100, int(parts[1])))
            except ValueError:
                signal = None
            return ssid, signal
    return None


def parse_proc_wireless(text: str, iface: str) -> int | None:
    """/proc/net/wireless: link quality (из 70) -> 0..100."""
    for line in text.splitlines():
        if line.strip().startswith(f"{iface}:"):
            try:
                quality = float(line.split()[2].rstrip("."))
            except (IndexError, ValueError):
                return None
            return max(0, min(100, round(quality * 100 / 70)))
    return None


class SystemMonitor:
    def __init__(self, model: StatusModel, *, sys_root: str = "/", interval: float = 1.0,
                 run_nmcli: bool = True) -> None:
        self.model = model
        self.root = Path(sys_root)
        self.interval = interval
        self.run_nmcli = run_nmcli
        self._prev: tuple[float, int, int] | None = None
        self._wifi: tuple[str, int | None] | None = None
        self._wifi_at = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # --- поток ------------------------------------------------------------------------------

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True, name="status-monitor")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll(time.monotonic())
            except Exception:  # noqa: BLE001 — статусная строка не должна ронять программу
                log.exception("Сбор данных статусной строки")
            self._stop.wait(self.interval)

    # --- один опрос (тестируется без потока) ---------------------------------------------------

    def poll(self, now: float) -> SystemStatus:
        ifaces = self._ifaces()
        up = [i for i in ifaces if self._read(f"sys/class/net/{i}/operstate") == "up"]
        wireless = [i for i in up if (self.root / f"sys/class/net/{i}/wireless").exists()]
        wired = [i for i in up if i not in wireless]
        rx, tx = self._rates(now, up)
        net: dict = {}
        if wired:  # провод приоритетнее (обычно и маршрут по умолчанию через него)
            net = {"net": NetKind.ETHERNET, "net_name": "Ethernet"}
        elif wireless:
            ssid, signal = self._wifi_info(now, wireless[0])
            net = {"net": NetKind.WIFI, "net_name": ssid or "Wi-Fi", "wifi_signal": signal}
        status = SystemStatus(rx_bps=rx, tx_bps=tx, temp_c=self._temp(),
                              mic_present=self._mic_present(), **net)
        self.model.set_system(status)
        return status

    def _read(self, rel: str) -> str | None:
        try:
            return (self.root / rel).read_text(encoding="ascii", errors="replace").strip()
        except OSError:
            return None

    def _ifaces(self) -> list[str]:
        try:
            names = sorted(p.name for p in (self.root / "sys/class/net").iterdir())
        except OSError:
            return []
        return [n for n in names if n != "lo" and (self.root / f"sys/class/net/{n}/device").exists()]

    def _rates(self, now: float, ifaces: list[str]) -> tuple[float, float]:
        rx = tx = 0
        for i in ifaces:
            rx += int(self._read(f"sys/class/net/{i}/statistics/rx_bytes") or 0)
            tx += int(self._read(f"sys/class/net/{i}/statistics/tx_bytes") or 0)
        prev, self._prev = self._prev, (now, rx, tx)
        if prev is None or now <= prev[0] or rx < prev[1] or tx < prev[2]:
            return 0.0, 0.0  # первый замер или смена интерфейса — счётчики не сравнимы
        dt = now - prev[0]
        return (rx - prev[1]) / dt, (tx - prev[2]) / dt

    def _temp(self) -> float | None:
        raw = self._read("sys/class/thermal/thermal_zone0/temp")
        try:
            return int(raw) / 1000 if raw else None
        except ValueError:
            return None

    def _mic_present(self) -> bool:
        try:
            return any(p.name.startswith("pcmC") and p.name.endswith("c")
                       for p in (self.root / "dev/snd").iterdir())
        except OSError:
            return False

    def _wifi_info(self, now: float, iface: str) -> tuple[str, int | None]:
        if self._wifi is not None and now - self._wifi_at < WIFI_POLL_S:
            return self._wifi
        info = self._nmcli() if self.run_nmcli else None
        if info is None:
            proc = self._read("proc/net/wireless") or ""
            info = ("", parse_proc_wireless(proc, iface))
        self._wifi, self._wifi_at = info, now
        return info

    def _nmcli(self) -> tuple[str, int | None] | None:
        try:
            out = subprocess.run(["nmcli", "-t", "-f", "ACTIVE,SIGNAL,SSID", "dev", "wifi", "list",
                                  "--rescan", "no"], capture_output=True, text=True,
                                 timeout=NMCLI_TIMEOUT_S, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            log.debug("nmcli недоступен: %s", exc)
            return None
        return parse_nmcli_wifi(out.stdout)
