"""Робот «Вася». Клиент S905: лицо + сеть (--server) + тестовые режимы (demo, stress, replay)."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from face.adapter import FaceAdapter  # noqa: E402


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Робот Вася — клиент приставки")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--demo", action="store_true", help="сценарий состояний/эмоций/рта/субтитров")
    mode.add_argument("--stress", action="store_true", help="поток случайных команд из другого потока")
    mode.add_argument("--replay", nargs="*", metavar="SCENARIO",
                      help="проиграть сценарии протокола (файлы/каталоги; без аргументов — все "
                           "из tests/fixtures/protocol/scenarios)")
    mode.add_argument("--server", nargs="?", const="", metavar="URL",
                      help="работа с сервером по WebSocket (ws://host:port/xiaozhi/v1/); без URL — "
                           "из VASYA_SERVER_URL. Токен — VASYA_DEVICE_TOKEN(_FILE)")
    p.add_argument("--talk-every", type=float, default=0.0, metavar="S",
                   help="--server без микрофона: «нажимать кнопку» каждые S секунд (0 — только "
                        "по SIGUSR1/пробелу)")
    p.add_argument("--mic", metavar="DEV", default="",
                   help="микрофон: alsa[:устройство] или pipewire[:цель] (иначе VASYA_AUDIO_CAPTURE)")
    p.add_argument("--speaker", metavar="DEV", default="",
                   help="динамик: alsa[:устройство] или pipewire[:цель] (иначе VASYA_AUDIO_PLAYBACK)")
    p.add_argument("--mic-gain", type=float, default=0.0, metavar="K",
                   help="усиление микрофона программно: 2 = вдвое громче (иначе VASYA_MIC_GAIN)")
    p.add_argument("--hands-free", action="store_true",
                   help="без кнопки: микрофон открыт постоянно, сервер ждёт «Вася» (клавиша M — выключить микрофон)")
    p.add_argument("--barge-in", action="store_true",
                   help="слать микрофон и во время ответа (перебивание речью); только с подавлением эха")
    p.add_argument("--no-mcp", action="store_true",
                   help="--server: не объявлять MCP-инструменты устройства (features.mcp=false)")
    p.add_argument("--talk-seconds", type=float, default=1.5,
                   help="длина тестовой фразы вместо микрофона, с")
    p.add_argument("--speed", type=float, default=1.0, help="ускорение пауз для --replay")
    p.add_argument("--once", action="store_true", help="--demo/--replay один раз, затем выход")
    p.add_argument("--rate", type=int, default=1000, help="команд в секунду для --stress")
    p.add_argument("--windowed", action="store_true", help="окно вместо полного экрана")
    p.add_argument("--face", choices=("auto", "classic", "e"), default=os.getenv("VASYA_FACE", "auto"),
                   help="auto: Вася E на ПК, прежнее лицо на KMS до приёмки")
    p.add_argument("--calm", action="store_true", help="спокойные позы без фоновых движений")
    p.add_argument("--no-gestures", action="store_true", help="отключить жесты")
    p.add_argument("--no-effects", action="store_true", help="не двигать фон и не рисовать свечение")
    p.add_argument("--no-direction", action="store_true", help="выбирать жесты только на клиенте")
    p.add_argument("--mouth-level-only", action="store_true", help="артикуляция только по громкости")
    p.add_argument("--size", default="1280x720", help="размер окна, напр. 1280x720")
    p.add_argument("--fps", type=int, default=30)
    p.add_argument("--display", choices=("auto", "kms", "sdl"), default="auto",
                   help="вывод: kms — напрямую через DRM (приставка), sdl — окно/SDL; auto — сам")
    p.add_argument("--stats", type=float, default=5.0, help="интервал лога FPS/RSS, с (0 — выкл.)")
    p.add_argument("--frames", type=int, default=0, help="остановиться после N кадров (0 — нет)")
    p.add_argument("--no-status", action="store_true", help="без статусной строки сверху")
    p.add_argument("--log-level", default="INFO")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    # под systemd время и уровень ставит journald — без дублирования в тексте
    fmt = ("%(levelname)s %(name)s: %(message)s" if os.environ.get("JOURNAL_STREAM")
           else "%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.basicConfig(level=args.log_level.upper(), format=fmt)
    try:
        width, height = (int(v) for v in args.size.lower().split("x", 1))
    except ValueError:
        logging.error("Неверный --size: %s", args.size)
        return 2

    from face.demo import run_demo, run_stress, start_thread
    from face.runner import FaceRunner, resolve_display
    if args.speed <= 0:
        logging.error("--speed должен быть > 0")
        return 2
    if args.replay is not None:
        from face.replay import collect
        from protocol import scenario
        try:
            files = collect(args.replay)
            for f in files:
                scenario.load(f)
        except (OSError, ValueError) as exc:
            logging.error("Сценарий не загружен: %s", exc)
            return 2
        if not files:
            logging.error("Сценарии не найдены: %s", args.replay)
            return 2

    display = resolve_display(args.display, args.windowed)
    use_e = args.face == "e" or (args.face == "auto" and display == "sdl")
    adapter = FaceAdapter(animation_enabled=use_e and not args.no_direction,
                          visemes_enabled=use_e and not args.mouth_level_only)
    net = None
    if args.server is not None:
        from net.client import NetThread, VasyaClient
        from net.config import ClientConfig, ConfigError
        from protocol_events import FaceEventDispatcher
        try:
            override = {"url": args.server} if args.server else {}
            if args.mic:
                override["capture"] = args.mic
            if args.speaker:
                override["playback"] = args.speaker
            if args.mic_gain:
                override["mic_gain"] = args.mic_gain
            if args.hands_free:
                override["hands_free"] = True
            if args.barge_in:
                override["barge_in"] = True
            config = ClientConfig.from_env(**override)
        except ConfigError as exc:
            logging.error("Настройки клиента: %s", exc)
            return 2

    def on_signal(signum, _frame):
        logging.info("Сигнал %s, завершаемся", signal.Signals(signum).name)
        adapter.close()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    stop = threading.Event()
    worker = None
    def then_close(target, *a):
        def run() -> None:
            try:
                target(adapter, stop, *a)
            finally:
                if args.once:
                    adapter.close()
        return start_thread(run)

    if args.demo:
        worker = then_close(run_demo, not args.once)
    elif args.replay is not None:
        from face.replay import run_replay
        worker = then_close(run_replay, args.replay, args.speed, not args.once)
    elif args.stress:
        worker = start_thread(run_stress, adapter, stop, args.rate)

    status = monitor = None
    if not args.no_status:
        from statusbar import StatusModel, SystemMonitor
        status = StatusModel()
        monitor = SystemMonitor(status)
        monitor.start()

    on_key = None
    camera = None
    if args.server is not None:
        dispatcher = FaceEventDispatcher(adapter)   # OFFLINE, дальше ведёт сетевой клиент
        mcp = None
        if not args.no_mcp:
            from net.device_tools import DeviceSettings, build_device_mcp, state_dir_from_env
            mcp = build_device_mcp(adapter, DeviceSettings(state_dir_from_env()),
                                   state=lambda: dispatcher.state.value, status=status)
        preview = None
        if use_e and os.environ.get("VASYA_CAMERA"):
            import vision
            preview = vision.set_preview
            camera = vision.start(config, lambda: dispatcher.state.value in (
                "LISTENING", "THINKING", "SPEAKING"), stop)
        net = NetThread(VasyaClient(config, dispatcher, status=status, camera_preview=preview,
                                    talk_seconds=args.talk_seconds, mcp=mcp))
        net.start()
        # «Кнопка» без микрофона и клавиатуры: kill -USR1 <pid>, пробел в окне, таймер
        signal.signal(signal.SIGUSR1, lambda *_: net.talk())
        on_key = lambda key: (net.talk() if key == "space"                      # noqa: E731
                              else net.mute() if key in ("m", "ь") else None)
        if args.talk_every > 0:
            worker = start_thread(_talk_timer, net, stop, args.talk_every)

    runner = FaceRunner(adapter, fps=args.fps, windowed=args.windowed, size=(width, height),
                        stats_interval=args.stats, max_frames=args.frames or None,
                        display=display, status=status, character=use_e, calm=args.calm,
                        gestures=not args.no_gestures, effects=not args.no_effects,
                        server_tracking=args.replay is not None or net is not None,
                        on_key=on_key)
    try:
        runner.run()
    finally:
        stop.set()
        if net:
            net.stop()
        if worker:
            worker.join(timeout=2)
        if camera:
            camera.join(timeout=3)
        if monitor:
            monitor.stop()
    return 0


def _talk_timer(net, stop: threading.Event, every: float) -> None:
    while not stop.wait(every):
        net.ask()


if __name__ == "__main__":
    raise SystemExit(main())
