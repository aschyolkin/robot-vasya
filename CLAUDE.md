# Проект «Робот» (голосовой помощник на Tronsmart Vega S95 Pro)

Рабочий каталог: `~/robot/`. Здесь только то, что **нельзя вывести из кода и самой системы**: железо, грабли,
договорённости. Текущее состояние (запущено ли, IP, нагрузка) всегда проверяй на живой приставке.

## Устройство

| | |
|---|---|
| Модель | Tronsmart Vega S95 Pro («MiniMX»), SoC Amlogic **S905** (gxbb, плата p200) |
| CPU | 4×Cortex-A53, **aarch64**, schedutil, до 2016 МГц (штатно 1,5 ГГц), ~48 °C в простое |
| ОЗУ | 1 ГБ физически, **787 МБ доступно** (остальное — видео/ядро); swap = zram 394 МБ zstd |
| Накопитель | eMMC 7,2 ГБ «NCard» (50 МГц, DDR); флешка Kingston DT101 G2 |
| Сеть | Ethernet 100 Мбит, Wi-Fi BCM43430 (только 2,4 ГГц, прошивка грузится, нет `clm_blob`) |
| Звук/микрофон | **Микрофона нет** — нужен USB-микрофон/звуковая карта. Вывод — HDMI или USB |
| Светодиод | `vega-s95:blue:on`: **1 = красный, 0 = синий** (полярность в DTS перевёрнута). Красный при загрузке, синий — загрузка завершена (`led-boot-status.service`) |
| ОС | Armbian (ophub) 26.11.0 trixie, ядро **6.12.114-ophub**, arm64, server |
| Адрес | `10.110.112.56` (MAC `00:15:18:01:81:31`, хост `armbian`), SSH **root по ключу** |
| Часовой пояс | Europe/Moscow |

Ядро уже настроено (bbr+fq, MGLRU, zram, journald 20 МБ, лишние службы выключены) — **пересборка ядра и
`mitigations=off` выигрыша не дадут**. Wi-Fi нужен, не отключать. Пароль root по умолчанию не менялся.

## Загрузка и риски (читать перед любыми правками системы)

- **Vendor U-Boot 2015.01** не видит разделов EPT, грузится сырым `mmc read`. Раскладка `instaboot` (836 МиБ):
  DTB `+0`, boot.scr `+0x400`, uInitrd `+0x800`, zImage `+0x10000`. Корень — ext4 `ROOTFS_EMMC`
  (UUID `d88e6862-8053-4734-a719-482ecc15b253`) с 1396 МиБ до конца диска, в Linux как `mmcblk2p1`
  через `blkdevparts=mmcblk2:5997M@1396M`.
- **`/usr/local/sbin/emmc-bootsync`** (хук `emmc-bootsync.path` + `-shutdown.service`) сам переписывает
  `instaboot` при смене ядра/initrd/`/boot/uEnv.txt`. **Не писать в загрузочную область вслепую**: только
  через этот скрипт или с полным бэкапом и сверкой (`BOOTDIR=<смонтированный /boot> emmc-bootsync`).
- **TWRP оставлен специально** (прошивка неродных систем). Загрузчик/boot/logo/misc не трогать.
  **Wipe data/system в TWRP сотрёт Armbian.**
- **Флешка** в порту контроллера `dwc2_a` грузится **первой** (свой корень). В другом порту U-Boot уйдёт в TWRP.
  Флешка — запасной путь: вставить и включить заново.
- **Холодный старт с eMMC** (2026-11-09): после ночного обесточивания встали в `(initramfs)` из-за `I/O error` при
  чтении eMMC («error loading journal»). Полное чтение eMMC с флешки — без ошибок, ФС цела. Добавлен
  `rootdelay=10` в `/boot/uEnv.txt` на eMMC; **результат холодной загрузки ещё не проверен**. Если повторится —
  ограничить режим eMMC в DTB (следующий вариант), не форматировать и не `fsck -y` вслепую.
- Бэкапы: `~/backup/s95pro/` (eMMC до `data`, boot0/boot1, env, README с восстановлением).
- Правка конфигов: сначала `cp` с таймстампом, после — `diff`. Без глобальных `sed` по повторяющимся паттернам.

## Цель проекта

Робот **«Вася»** (в ТЗ — «JARVIS»; слово активации — **«Вася»**, не «Джарвис»): русскоязычный голосовой
ассистент с лицом на экране. Архитектура **клиент–сервер** (ТЗ v2, `docs/tz/`):

- **Клиент — эта приставка**: готовое лицо, ALSA, Opus, WebSocket-клиент, локальная диагностика.
  **Никаких STT/TTS/LLM-моделей, Docker, Chromium/Electron.**
- **Сервер — TrueNAS SCALE 25.10 `10.110.111.2`** (Ryzen 7 5825U, 32 ГБ, Radeon Vega iGPU; SSH/API — `truenas_admin`,
  пароль у пользователя). Сервисы — **приложения TrueNAS**: своё — Custom App по образцу `aiarr` (образ собирается на
  NAS, `server/deploy/deploy.sh`); **если приложение есть в каталоге TrueNAS — ставить его, а не своё** (n8n уже стоит):
  собственный FastAPI, VAD, ASR (benchmark whisper.cpp vs Sherpa-ONNX), TTS (benchmark Silero vs Piper),
  DeepSeek API, Tool Registry + MCP, PostgreSQL, n8n, Docker Compose. CPU — обязательный baseline.
- **Протокол**: поднабор XiaoZhi WebSocket **v1** (JSON text frames + raw Opus binary frames; uplink 16 кГц,
  downlink 24 кГц, кадр 60 мс). XiaoZhi Server не используем; v2/v3 не делаем.
- Wake word — серверный Vosk, **только после работающего ручного цикла**.
- **Из Яндекс Станции** (`10.110.112.111`) облачные SpeechKit и слово «Алиса» не берём (закрыто, нарушение условий).

## Что уже есть в каталоге

| Путь | Что это |
|---|---|
| `PLAN.md` | дорожная карта: этапы, статус, открытые вопросы — **смотреть первым** |
| `docs/tz/` | действующий комплект ТЗ v2 (`RULES.md` — общие правила, ниже их выжимка) |
| `docs/tz-v1/` | архив первого ТЗ (всё локально на приставке) — не действует |
| `client/assets/face/` | лицо Васи: SVG пользователя (20 эмоций) → PNG-слои (`client/tools/build_face_assets.py`, только на ПК). На приставке — только pygame |
| `jarvis-face/` | старое лицо JARVIS — **больше не используется** (заменено по просьбе пользователя 2026-11-09) |
| `client/` | клиент приставки (`src/`, `tests/`): лицо (`FaceAdapter`, demo/replay) + WebSocket-клиент `net/` (`--server`), см. `client/README.md` |
| `protocol/` | общий пакет протокола (без зависимостей) + симулятор; сверка с upstream — `protocol/UPSTREAM.md` |
| `tests/` | тесты протокола и golden fixtures (`tests/fixtures/protocol/`); запуск из `~/robot`: `python3 -m unittest discover -s tests` |
| `n8n/` | флоу Васи для n8n (отдельные, `vasya-*`): генератор, экспорт без credentials, `deploy.sh`, тесты (`n8n/README.md`) |
| `server/` | FastAPI-сервер: server/01 + Tool Registry и Device MCP (server/06), mock-провайдеры, только ПК (`server/README.md`); тесты: `python -m unittest discover -s server/tests -t .` |

На приставке: X11 **нет**. Лицо выводится **своим KMS-выводом** (`client/src/face/kms.py`: pygame рисует в память,
кадр копируется в DRM dumb buffer, page flip; родной режим монитора 1920x1080, рисуем сразу в нём; `VASYA_KMS_MODE=1280x720` — принудительно) — 30 FPS, RSS 68 МБ. EDID монитора иногда не читается — тогда в списке режимов нет 1280x720; программное растяжение кадра давало мыло, поэтому его убрали.
**SDL `kmsdrm` (EGL/GBM на lima) на этом железе даёт чёрный экран**, хотя DRM считает кадр выведенным и FPS
нормальный: замеры FPS тогда ничего не доказывают — видимость проверять глазами. `LIBGL_ALWAYS_SOFTWARE=1`
падает (segfault). Нужен только `python3-pygame` (EGL-пакеты больше не нужны). Запуск от пользователя
**`andrey`** (не root; он в группе `video`, и при запуске без X11/Wayland становится DRM master), код —
`/home/andrey/robot/` (копировать `rsync` без `.venv`/`__pycache__`). Микрофона пока нет.
Сеть клиента — `python3-websockets` 15.0.1 (Debian). Токен устройства на приставке — только `/etc/vasya/device.token` (root 0600).
Рабочий сервер — приложение «vasya» на TrueNAS, клиент ходит на `ws://10.110.111.2:30766/xiaozhi/v1/` (`server/README.md`).
ASR на NAS — контейнер `asr` приложения «vasya» (sherpa-onnx + GigaAM v2, временно до бенчмарка server/02). Пока у приставки нет
микрофона, голосовой цикл проверяется клиентом на ноутбуке (HP ProBook, PipeWire: `--mic pipewire --speaker pipewire`,
ALSA-плагина PipeWire там нет — `arecord -D default` пишет тишину), см. `client/README.md`. Режим без кнопки —
`--hands-free`; перебивание `--barge-in` — только через AEC (`client/deploy/aec-load.sh`: модуль в работающий PipeWire; отдельный `pipewire -c` ломает звук), запуск — `client/vasya-laptop.sh`.
БД — каталожное приложение «vasya-db» (postgres 18, порт не публикуется; `api` в его сети `ix-vasya-db_default`,
поэтому vasya-db должна работать раньше vasya). История и память в коде по умолчанию выключены, на NAS включены (`compose.yaml`).
Для отладки сервер на ПК в сеть не открываем: `--host 127.0.0.1` + `ssh -N -R 127.0.0.1:18766:127.0.0.1:18766 andrey@<приставка>`,
клиент — `--server ws://127.0.0.1:18766/xiaozhi/v1/`. Свой сервер на ПК гасить `pkill -f "^\.venv/bin/python -m server"`
(без `^` pkill заденет собственную оболочку).
Останавливать фоновое лицо по ssh: `pkill -f "^python3 src/main.py"` (без `^` pkill убивает собственную ssh-сессию).
**Автозапуск**: `vasya-client.service` (enabled, юнит из `client/deploy/`, настройки `/etc/vasya/client.env`, токен
`/etc/vasya/device.token` — root 0600, через `LoadCredential`). Для ручных запусков лица сначала
`systemctl stop vasya-client` — иначе экран занят. После правки кода на приставке — `systemctl restart vasya-client`.

## Рабочие заметки

- Python-окружения — `python3 -m venv --system-site-packages .venv` (системный `python3-pygame`/`numpy`
  экономят место и время сборки на ARM). На ПК — `~/robot/.venv` (pygame, pytest).
- Проверка CPU/температуры: `cat /sys/class/thermal/thermal_zone0/temp`, `cpufreq` в `/sys/devices/system/cpu/`.
- Журнал в zram (`/var/log` = RAM, перезагрузка стирает) — для отладки сбоев загрузки смотреть `dmesg` сразу.
- Память Claude о приставке: `~/.claude/projects/-home-andrey-openwrt/memory/s95pro-armbian.md`.
- apt на приставке качает медленно (~60 МБ — десятки минут); ставить с `--no-install-recommends`, но проверять,
  не выпали ли нужные рекомендованные пакеты.

---

## Правила разработки (выжимка `docs/tz/RULES.md`)

### Жёсткие ограничения

1. Готовое лицо не перерисовывать и не переписывать — только адаптер.
2. На приставке не запускать STT/TTS/LLM, Docker, Chromium, Electron.
3. Аудио не отправлять в DeepSeek и n8n; raw audio и полные транскрипты по умолчанию не сохранять.
4. Не выполнять shell-команды от LLM; LLM не выбирает произвольные URL/webhook.
5. n8n, PostgreSQL, ASR/TTS-эндпоинты не открывать в интернет.
6. Модель AMD GPU и поддержку ROCm не предполагать; CPU-инференс — рабочий fallback.
7. Не грузить несколько ASR/TTS-моделей одновременно в production без замеров.
8. Wake word — только после успешного ручного голосового цикла.
9. Не реализовывать XiaoZhi binary protocol v2/v3; не заявлять полной совместимости с ESP32-прошивками.
10. Ключ DeepSeek — только на сервере, клиенту не передавать. Секреты — только env/secrets.
11. Приложение не запускать от root. Не предполагать наличие пакетов/устройств — проверять.

### Порядок этапов (по одному, следующий — только по запросу)

`architecture` → `protocol` → `client/01` лицо → `client/02` аудио+Opus → `server/01` FastAPI →
`server/02` STT → `server/03` TTS → `server/04` VAD/wake → `server/05` DeepSeek → `server/06` MCP →
`server/07` n8n → `client/03` WebSocket → `client/04` деплой клиента → `server/08` деплой сервера →
`server/09` память → `n8n/01` → `tests/ACCEPTANCE`. Статус — в `PLAN.md`.

Этапы, зависящие от протокола, не начинать до согласования схем `docs/tz/protocol/XIAOZHI_COMPATIBILITY.md`.
Поля сообщений сверять с upstream-исходниками XiaoZhi (`78/xiaozhi-esp32`, `docs/websocket.md`,
`docs/mcp-protocol.md`) и фиксировать commit/tag.

### Workflow

- До правок: изучить код и окружение, сообщить точки интеграции, план минимальных изменений,
  неподтверждённые предположения.
- После правок: тесты, список изменённых файлов, команды проверки; **отделять автоматические проверки от
  проверок на реальных приставке/сервере**; не заявлять работу железа без фактического теста.

### Реализация

- Python 3, type hints публичных интерфейсов; сервер — FastAPI + asyncio, Pydantic, httpx.
- `logging`, без `print`; таймауты на все внешние вызовы; ограниченные очереди и размеры кадров/сообщений.
- Корректная отмена задач, SIGINT/SIGTERM; UI-цикл не блокировать (pygame — только в главном потоке).
- Внешние зависимости — за provider-адаптерами. `.env`, аудио, модели, логи, БД, временные файлы — в `.gitignore`.
- Ресурсы приставки: доступно ~550 МБ RAM; лицо — 68 МБ RSS при 30 FPS (KMS-вывод), лицо + WebSocket-клиент — 80 МБ. Цель лица 25–30 FPS, fallback 15.
