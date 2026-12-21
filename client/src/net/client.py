"""WebSocket-клиент XiaoZhi v1 к серверу «Васи» (ТЗ client/03, схемы — общий пакет ../protocol).

Живёт в своём потоке с asyncio-циклом (`NetThread`); pygame остаётся в главном. Все вызовы
`FaceEventDispatcher` идут из этого цикла, поэтому состояние считается в одном месте:

    connect → hello → server hello (session_id) → IDLE
    talk(): IDLE → listen start → Opus uplink → listen stop → THINKING
            сервер: stt → llm → tts start → (sentence_start + Opus)… → tts stop → IDLE
    обрыв → OFFLINE, сброс сессии (Opus, очереди, uplink), backoff + jitter, новый hello.

Команды, пришедшие без связи, отбрасываются, а не копятся: после переподключения ничего
автоматически не повторяется. Токен — только в заголовке Authorization, в лог не пишется.
"""

from __future__ import annotations

import asyncio
import logging
import random
import threading
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus

import core.states  # noqa: F401  (путь к пакету protocol)
from core.states import AssistantState
from protocol import (Abort, AudioParams, ClientHello, Custom, Direction, Event, Listen,
                      ListenMode, ListenState,
                      Mcp, ProtocolError, ServerHello, Stt, Tts, TtsState, Unknown, decode, encode)
from protocol.audio import MAX_OPUS_PACKET_BYTES, UPLINK_SAMPLE_RATE
from protocol.codec import MAX_JSON_BYTES
from protocol.opus import OpusEncoder, OpusError
from protocol_events import FaceEventDispatcher

from .audio import DownlinkMeter, TestUplink, apply_gain, pcm_level
from .audio_io import (AudioCapture, AudioDeviceError, AudioPlayback, capture_command,
                       playback_command)
from .config import ClientConfig
from .playback import PlaybackReport

log = logging.getLogger(__name__)
# Свой логгер для websockets не ниже INFO: на DEBUG библиотека пишет заголовки рукопожатия
# (Authorization: Bearer <токен>) и начало каждого кадра (тексты пользователя).
_WS_LOG = logging.getLogger("net.client.websockets")
_WS_LOG.setLevel(logging.INFO)

S = AssistantState
S2C = Direction.SERVER_TO_CLIENT
C2S = Direction.CLIENT_TO_SERVER
MCP_RATE_PER_S = 10.0                      # MCP-запросов сервера в секунду (с пачкой MCP_BURST)
MCP_BURST = 20
CLOSE_PROTOCOL_ERROR = 1002
CLOSE_REPLACED = 4002                      # сервер: это устройство подключилось заново
RTT_INTERVAL_S = 10.0
RTT_TIMEOUT_S = 10.0
DEFAULT_TALK_S = 1.5
PLAYBACK_DRAIN_TIMEOUT_S = 4.0   # 50 кадров по 60 мс и секунда на запуск плеера
ECHO_TAIL_S = 0.6        # без подавления эха: столько после ответа микрофон ещё не слушаем (хвост из динамика)
MIC_RETRY_S = 3.0        # микрофон отвалился в режиме без кнопки — пауза перед новой попыткой


def backoff_delay(attempt: int, initial: float, maximum: float,
                  rng: Callable[[], float] = random.random) -> float:
    """Экспоненциальная пауза с jitter: [cap/2, cap], cap = min(maximum, initial·2^attempt)."""
    cap = min(maximum, initial * 2 ** min(attempt, 16))
    return cap / 2 + rng() * cap / 2


class LimitedLog:
    """Warning не чаще `limit` раз за `window_s` на ключ: мусор от сервера не забьёт журнал."""

    def __init__(self, logger: logging.Logger, limit: int = 5, window_s: float = 60.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.logger = logger
        self.limit = limit
        self.window_s = window_s
        self.clock = clock
        self._seen: dict[str, tuple[float, int]] = {}

    def warning(self, key: str, msg: str, *args: Any) -> None:
        now = self.clock()
        start, count = self._seen.get(key, (now, 0))
        if now - start >= self.window_s:
            if count > self.limit:
                self.logger.warning("…ещё %d похожих сообщений подавлено (%s)",
                                    count - self.limit, key)
            start, count = now, 0
        count += 1
        self._seen[key] = (start, count)
        if count <= self.limit:
            self.logger.warning(msg, *args)


@dataclass
class ClientStats:
    abort_to_exit_ms: float | None = None
    attempts: int = 0          # попыток соединения
    sessions: int = 0          # успешных hello
    audio_in: int = 0          # принятых downlink-кадров
    audio_out: int = 0         # отправленных uplink-кадров
    dropped_audio: int = 0     # downlink вне tts start..stop, слишком большой или битый
    ignored_text: int = 0      # битые, неизвестные, чужой session_id, mcp
    rejected: int = 0          # отказов сервера (HTTP-статус при рукопожатии)
    mcp_requests: int = 0      # обработанных MCP-сообщений сервера


class HandshakeFailed(Exception):
    pass


class VasyaClient:
    def __init__(self, config: ClientConfig, dispatcher: FaceEventDispatcher, *,
                 status: Any = None, talk_seconds: float = DEFAULT_TALK_S,
                 rng: Callable[[], float] = random.random,
                 mcp: Any = None,
                 camera_preview: Callable[[bool], None] | None = None,
                 connector: Callable[..., Awaitable[ClientConnection]] = connect) -> None:
        self.config = config
        self.dispatcher = dispatcher
        self.dispatcher.defer_direction = True  # подсказки воспроизводит DownlinkMeter
        self.status = status       # statusbar.StatusModel или None
        self.camera_preview = camera_preview
        self.talk_seconds = talk_seconds
        self.mcp = mcp             # protocol.mcp.DeviceMcpServer или None (тогда features.mcp=false)
        self._mcp_tokens = float(MCP_BURST)
        self._mcp_at = time.monotonic()
        self.rng = rng
        self._connect = connector
        self.stats = ClientStats()
        self._warn = LimitedLog(log)
        self.muted = False            # режим без кнопки: микрофон выключен пользователем (клавиша M)
        self._reset_session()

    # --- состояние сессии -------------------------------------------------------------------

    def _reset_session(self) -> None:
        self.ws: ClientConnection | None = None
        self.session_id: str | None = None
        self._downlink_open = False   # между tts start и tts stop
        self._finish_task: asyncio.Task | None = None
        self._next_attention: Custom | None = None
        self._report: PlaybackReport | None = None
        self._quiet_frames_ms = 0
        self.stats.abort_to_exit_ms = None
        self._uplink_open = False     # между listen start и listen stop
        self._meter: DownlinkMeter | None = None
        self._uplink_src: TestUplink | None = None
        self._player: AudioPlayback | None = None     # динамик (config.playback)
        self._mic_encoder: OpusEncoder | None = None  # Opus микрофона: состояние на сессию
        self._stream_task: asyncio.Task | None = None # режим без кнопки: непрерывный микрофон
        self._quiet_until = 0.0                       # до этого момента микрофон не шлём (эхо ответа)
        self._tasks: set[asyncio.Task] = set()
        self._uplink_task: asyncio.Task | None = None

    @property
    def state(self) -> AssistantState:
        return self.dispatcher.state

    @property
    def connected(self) -> bool:
        return self.session_id is not None

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    # --- цикл подключения -------------------------------------------------------------------

    async def run(self, stop: asyncio.Event) -> None:
        """Подключение с переподключением, пока не выставят stop."""
        if self.config.insecure:
            log.warning("ws:// без TLS: токен и звук идут открыто — только доверенная домашняя сеть")
        attempt = 0
        while not stop.is_set():
            outcome = await self._connect_once(stop)
            if stop.is_set():
                break
            if outcome == "session":
                attempt = 0
            elif outcome in ("rejected", "replaced"):
                attempt = 64   # нет смысла долбить сервер: сразу максимальная пауза
            delay = backoff_delay(attempt, self.config.backoff_initial_s,
                                  self.config.backoff_max_s, self.rng)
            attempt += 1
            log.info("Переподключение через %.1f с", delay)
            try:
                await asyncio.wait_for(stop.wait(), delay)
            except asyncio.TimeoutError:
                pass

    async def _connect_once(self, stop: asyncio.Event) -> str:
        """Одно соединение целиком. Итог: session | failed | rejected | replaced."""
        cfg = self.config
        self.stats.attempts += 1
        self.dispatcher.on_event(Event.CONNECT)
        headers = {"Authorization": f"Bearer {cfg.token}", "Protocol-Version": "1",
                   "Device-Id": cfg.device_id, "Client-Id": cfg.client_id}
        try:
            ws = await self._connect(
                cfg.url, additional_headers=headers, max_size=MAX_JSON_BYTES, compression=None,
                proxy=None, open_timeout=cfg.open_timeout_s, ping_interval=cfg.ping_interval_s,
                ping_timeout=cfg.ping_timeout_s, close_timeout=2, user_agent_header="vasya-client",
                logger=_WS_LOG)
        except InvalidStatus as exc:
            self.stats.rejected += 1
            log.error("Сервер отклонил подключение: HTTP %d", exc.response.status_code)
            self.dispatcher.on_disconnect()
            return "rejected"
        except (OSError, InvalidHandshake, asyncio.TimeoutError) as exc:
            log.warning("Нет связи с сервером: %s", _describe(exc))
            self.dispatcher.on_disconnect()
            return "failed"

        outcome = "failed"
        try:
            hello = await self._handshake(ws)
            self._start_session(ws, hello)
            outcome = "session"
            log.info("Сессия %s: downlink %d Гц, кадр %d мс", hello.session_id,
                     hello.audio_params.sample_rate, hello.audio_params.frame_duration)
            receiver = asyncio.create_task(self._receive(ws))
            stopper = asyncio.create_task(stop.wait())
            try:
                await asyncio.wait({receiver, stopper}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                stopper.cancel()
                if not receiver.done():
                    await ws.close(1000, "client shutdown")
                await asyncio.gather(receiver, return_exceptions=True)
            if ws.close_code == CLOSE_REPLACED:
                log.warning("Сервер закрыл сессию: это устройство подключилось ещё раз (4002)")
                outcome = "replaced"
            elif not stop.is_set():
                log.warning("Связь с сервером потеряна (код %s)", ws.close_code)
        except HandshakeFailed as exc:
            log.warning("Рукопожатие не удалось: %s", exc)
        except OpusError as exc:
            log.error("Opus недоступен, сессия невозможна: %s", exc)
        except ConnectionClosed as exc:
            log.warning("Соединение закрыто при рукопожатии (код %s)", exc.rcvd.code if exc.rcvd else "—")
        finally:
            await self._end_session()
            await ws.close()
            self.dispatcher.on_disconnect()
        return outcome

    async def _handshake(self, ws: ClientConnection) -> ServerHello:
        features = {"mcp": self.mcp is not None, "aec": False}
        if self.camera_preview is not None:
            features["camera_preview"] = True
        if self.config.playback:
            features["playback"] = True
        if getattr(self.dispatcher.adapter, "animation_enabled", False):
            features["animation"] = True
        elif getattr(self.dispatcher.adapter, "visemes_enabled", False):
            features["interruption"] = True
        hello = ClientHello(audio_params=AudioParams(UPLINK_SAMPLE_RATE, self.config.frame_ms),
                            features=features)
        await ws.send(encode(hello))
        try:
            frame = await asyncio.wait_for(ws.recv(), self.config.hello_timeout_s)
        except asyncio.TimeoutError:
            await ws.close(1000, "hello timeout")
            raise HandshakeFailed(f"нет server hello за {self.config.hello_timeout_s:g} с") from None
        if isinstance(frame, bytes):
            await ws.close(CLOSE_PROTOCOL_ERROR, "binary before hello")
            raise HandshakeFailed("бинарный кадр до server hello")
        try:
            msg = decode(frame, S2C)
        except ProtocolError as exc:
            await ws.close(CLOSE_PROTOCOL_ERROR, "bad hello")
            raise HandshakeFailed(f"битый server hello: {exc}") from None
        if not isinstance(msg, ServerHello) or not msg.session_id:
            await ws.close(CLOSE_PROTOCOL_ERROR, "expected hello")
            raise HandshakeFailed(f"первым пришёл {msg.type!r}, а не hello с session_id")
        return msg

    def _start_session(self, ws: ClientConnection, hello: ServerHello) -> None:
        self.ws = ws
        self.session_id = hello.session_id
        self.stats.sessions += 1
        ap = hello.audio_params
        buffer_ms = 0
        if self.config.playback:
            buffer_ms = self.config.playback_buffer_ms
            if buffer_ms is None:
                buffer_ms = 200 if self.config.playback.strip().startswith("alsa") else 60
            self._player = AudioPlayback(playback_command(self.config.playback, ap.sample_rate))
            self._spawn(self._player.run())
        adapter = self.dispatcher.adapter
        self._meter = DownlinkMeter(
            ap.sample_rate, ap.frame_duration, self.dispatcher.on_audio_level, player=self._player,
            buffer_s=buffer_ms / 1000, on_progress=self._playback_progress,
            on_articulation=(adapter.set_articulation if getattr(adapter, "visemes_enabled", False)
                             else None),
            on_direction=adapter.set_direction if getattr(adapter, "animation_enabled", False) else None,
        )
        if self.config.capture:
            self._mic_encoder = OpusEncoder(UPLINK_SAMPLE_RATE, self.config.frame_ms)
        else:
            self._uplink_src = TestUplink(self.config.frame_ms)
        self._spawn(self._meter.run())
        if self.status is not None:
            self._spawn(self._measure_rtt(ws))
        self.dispatcher.on_message(hello, S2C)   # CONNECTING -> IDLE
        if self.config.hands_free and not self.muted:
            self._stream_task = self._spawn(self._stream_mic())

    async def _end_session(self) -> None:
        """Обрыв/завершение: всё, что относится к сессии, сбрасывается (ТЗ client/03 Reconnect)."""
        if self.camera_preview is not None:
            self.camera_preview(False)
        tasks = list(self._tasks)
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._record_playback("disconnect")
        if self._meter is not None:
            self._meter.close()
        if self._uplink_src is not None:
            self._uplink_src.close()
        if self._mic_encoder is not None:
            self._mic_encoder.close()
        if self._player is not None:
            await self._player.close()
        if self.status is not None:
            self.status.set_server_rtt(None)
            self.status.set_mic_live(False)
            self.status.set_speech("")
        self._reset_session()

    # --- приём ------------------------------------------------------------------------------

    async def _receive(self, ws: ClientConnection) -> None:
        try:
            async for frame in ws:
                if isinstance(frame, bytes):
                    self._on_binary(frame)
                else:
                    await self._on_text(frame)
        except ConnectionClosed:
            pass

    async def _on_text(self, raw: str) -> None:
        try:
            msg = decode(raw, S2C)
        except ProtocolError as exc:
            self.stats.ignored_text += 1
            self._warn.warning("bad-json", "Отброшен кадр от сервера: %s", exc)
            return
        if isinstance(msg, Unknown):
            self.stats.ignored_text += 1
            self._warn.warning("unknown", "Неподдерживаемый тип %r — игнор", msg.type[:32])
            return
        if isinstance(msg, ServerHello):
            self.stats.ignored_text += 1
            self._warn.warning("hello", "Повторный server hello — игнор")
            return
        if msg.session_id != self.session_id:
            self.stats.ignored_text += 1
            self._warn.warning("sid", "Сообщение %s с чужим session_id — игнор", msg.type)
            return
        if isinstance(msg, Mcp):
            self._on_mcp(msg)
            return
        if isinstance(msg, Custom) and msg.namespace == "jarvis" and msg.event == "camera_preview":
            visible = msg.payload.get("visible")
            if self.camera_preview is not None and type(visible) is bool:
                self.camera_preview(visible)
            return
        if isinstance(msg, Custom) and msg.namespace == "jarvis" and msg.event == "speech_status":
            if self.status is not None and not self.muted:
                self.status.set_speech(msg.payload.get("state"))
            return
        if self.status is not None and (isinstance(msg, Stt) or
                (isinstance(msg, Custom) and msg.namespace == "jarvis" and msg.event == "attention"
                 and msg.payload.get("state") == "thinking")):
            self.status.set_speech("")
        if isinstance(msg, Custom) and msg.namespace == "playback":
            if self._downlink_open and self._report:
                self._report.marker(msg)
            return
        if isinstance(msg, Tts):
            if msg.state is TtsState.START:
                if self.status is not None:
                    self.status.set_speech("")
                if self._finish_task is not None or self._downlink_open:
                    # Следующая реплика уже началась, а предыдущая ещё звучит.
                    await self._discard_speech("replaced")
                    self.dispatcher.on_message(Tts(msg.session_id, TtsState.STOP), S2C)
                    self.dispatcher.adapter.clear_caption(flush=True)
                if self._meter is not None:
                    self._meter.sentence(None)
                    if self.config.playback and self._player:
                        self._report = PlaybackReport(self._meter, self._player, self.stats.dropped_audio)
                self._downlink_open = True
            elif (msg.state is TtsState.STOP and msg.interrupted
                  and (self._downlink_open or self._finish_task is not None)):
                await self._discard_speech()
            elif not self._downlink_open:
                # Сюда попадают и подсказки, пришедшие вслед за локальным abort.
                self.stats.ignored_text += 1
                return
            elif msg.state is TtsState.SENTENCE_START and self._meter is not None:
                self._meter.sentence(msg.direction)
            elif msg.state is TtsState.STOP:
                self._downlink_open = False
                if self._meter is not None and (self._player or self._meter.animated):
                    self._finish_task = self._spawn(self._finish_speech(msg, self._meter))
                    return
                self._start_echo_tail()
                if self._meter is not None:
                    self._meter.flush()
        if (self._finish_task is not None and isinstance(msg, Custom)
                and msg.namespace == "jarvis" and msg.event == "attention"):
            self._next_attention = msg
            return
        self.dispatcher.on_message(msg, S2C)
        if self._uplink_open and self.state is not S.LISTENING:
            # сервер начал говорить, пока мы слушали: микрофон больше не шлём
            self._stop_uplink()

    def _start_echo_tail(self) -> None:
        self._quiet_until = time.monotonic() + ECHO_TAIL_S
        self._quiet_frames_ms = 0

    def _block_echo(self, pcm: bytes) -> bool:
        if self.config.barge_in:
            return False
        if self.state is S.SPEAKING:
            return True
        if time.monotonic() >= self._quiet_until:
            return False
        if self.config.adaptive_echo_tail:
            # Пропускаем только после 120 мс тишины подряд. Шум оставляет прежние 600 мс.
            self._quiet_frames_ms = (self._quiet_frames_ms + self.config.frame_ms
                                     if pcm_level(pcm) == 0 else 0)
            if self._quiet_frames_ms >= 120:
                self._quiet_until = 0.0
        return True

    def _playback_progress(self, completed: int) -> None:
        if self._report is not None:
            for msg in self._report.played(self.session_id, completed, self.stats.dropped_audio):
                self._spawn(self._send_text(msg))

    def _record_playback(self, outcome: str, abort_ms: float | None = None) -> None:
        report, self._report = self._report, None
        if report and self.config.playback_metrics:
            report.record(self.session_id, outcome, self.stats.dropped_audio, abort_ms)

    async def _finish_speech(self, stop: Tts, meter: DownlinkMeter) -> None:
        """EOF даёт плееру доиграть буфер. WebSocket и abort остаются доступны."""
        outcome = "completed"
        try:
            if not self._report:
                await asyncio.wait_for(meter.wait_idle(), PLAYBACK_DRAIN_TIMEOUT_S)
            else:
                finished = await asyncio.wait_for(meter.finish(), PLAYBACK_DRAIN_TIMEOUT_S)
                if self._finish_task is not asyncio.current_task():
                    return
                if not finished:
                    outcome = "failed"
                    meter.flush()
                else:
                    self._playback_progress(meter.frames)
        except asyncio.TimeoutError:
            if self._finish_task is not asyncio.current_task():
                return
            log.warning("Истекло время ожидания вывода, сброс остатка речи")
            outcome = "timeout"
            meter.flush()
            if self._player is not None:
                await self._player.flush()
        if self._finish_task is not asyncio.current_task():
            return
        self._record_playback(outcome)
        self._finish_task = None
        self._start_echo_tail()
        self.dispatcher.on_message(stop, S2C)
        if self._next_attention is not None:
            self.dispatcher.on_message(self._next_attention, S2C)
            self._next_attention = None

    async def _discard_speech(self, outcome: str = "abort") -> None:
        """Отменить анимацию до первого await и дождаться остановки плеера."""
        started = time.monotonic()
        speaking = self._downlink_open or self._finish_task is not None
        self._downlink_open = False
        if self._finish_task is not None:
            self._finish_task.cancel()
            self._finish_task = None
        self._next_attention = None
        if self._meter is not None:
            self._meter.flush()
        elapsed = None
        if self._player is not None:
            if await self._player.flush():
                elapsed = (time.monotonic() - started) * 1000
            else:
                outcome = "exit_timeout"
        if speaking:
            self._start_echo_tail()
            self.stats.abort_to_exit_ms = elapsed
            self._record_playback(outcome, elapsed)

    def _on_mcp(self, msg: Mcp) -> None:
        if self.mcp is None:
            self.stats.ignored_text += 1
            self._warn.warning("mcp", "MCP от сервера, а features.mcp=false — игнор")
            return
        now = time.monotonic()
        self._mcp_tokens = min(float(MCP_BURST),
                               self._mcp_tokens + (now - self._mcp_at) * MCP_RATE_PER_S)
        self._mcp_at = now
        if self._mcp_tokens < 1.0:
            self.stats.ignored_text += 1
            self._warn.warning("mcp-rate", "Слишком частые MCP-запросы сервера — отброшен")
            return
        self._mcp_tokens -= 1.0
        self.stats.mcp_requests += 1
        reply = self.mcp.handle(msg.payload)   # белый список и проверка аргументов — внутри
        if reply is not None:
            self._spawn(self._send_text(Mcp(self.session_id, reply)))

    def _on_binary(self, packet: bytes) -> None:
        if len(packet) > MAX_OPUS_PACKET_BYTES:
            self.stats.dropped_audio += 1
            self._warn.warning("big", "Opus-пакет %d байт > %d — отброшен", len(packet),
                               MAX_OPUS_PACKET_BYTES)
            return
        if not self._downlink_open or self.state is not S.SPEAKING:
            self.stats.dropped_audio += 1
            self._warn.warning("early", "Аудио от сервера вне tts start..stop — отброшено")
            return
        if self._meter is None or not self._meter.feed(packet):
            self.stats.dropped_audio += 1
            self._warn.warning("opus", "Битый Opus-пакет от сервера — пропущен")
            return
        self.stats.audio_in += 1

    # --- команды (вызывать в цикле клиента; из других потоков — через NetThread) ------------

    async def talk(self, duration_s: float | None = None) -> str:
        """Одна «кнопка»: IDLE — фраза (тестовый uplink), LISTENING — стоп, ответ — прервать."""
        state = self.state
        if not self.connected:
            log.info("Нет связи с сервером — команда отброшена")
            return "offline"
        if self.config.hands_free:
            # режим без кнопки: «кнопка» = слушай без «Вася»; во время ответа — прервать
            if state in (S.THINKING, S.SPEAKING):
                await self.abort()
                return "abort"
            if state is S.IDLE and not self.muted:
                await self._send_text(Listen(self.session_id, ListenState.DETECT, text="кнопка"))
                return "attention"
            return "ignored"
        if state is S.IDLE:
            if await self.listen_start():
                if self._mic_encoder is not None:
                    self._uplink_task = self._spawn(self._send_mic())
                else:
                    self._uplink_task = self._spawn(self._send_phrase(duration_s or self.talk_seconds))
                return "listen"
            return "failed"
        if state is S.LISTENING:
            await self.listen_stop()
            return "stop"
        if state in (S.THINKING, S.SPEAKING):
            await self.abort()
            return "abort"
        log.info("Команда в состоянии %s — игнор", state.value)
        return "ignored"

    async def ask(self) -> str:
        """Только начать фразу, если свободен (таймер --talk-every не прерывает ответ)."""
        if self.connected and self.state is S.IDLE:
            return await self.talk()
        return "busy"

    async def listen_start(self) -> bool:
        if not self.connected or self.state is not S.IDLE:
            return False
        msg = Listen(self.session_id, ListenState.START, self.config.mode)
        if not await self._send_text(msg):
            return False
        self._uplink_open = True
        self.dispatcher.on_message(msg, C2S)
        return True

    async def listen_stop(self) -> bool:
        if not self._uplink_open:
            return False
        self._stop_uplink()
        msg = Listen(self.session_id, ListenState.STOP)
        self.dispatcher.on_message(msg, C2S)
        return await self._send_text(msg)

    async def abort(self) -> bool:
        if not self.connected or self.state not in (S.LISTENING, S.THINKING, S.SPEAKING):
            return False
        self._stop_uplink()
        await self._discard_speech()
        msg = Abort(self.session_id)
        self.dispatcher.on_message(msg, C2S)
        return await self._send_text(msg)

    async def send_audio(self, packet: bytes) -> bool:
        """Uplink-кадр: только между listen start и listen stop."""
        if not self._uplink_open or self.ws is None or len(packet) > MAX_OPUS_PACKET_BYTES:
            return False
        try:
            await self.ws.send(packet)
        except ConnectionClosed:
            return False
        self.stats.audio_out += 1
        return True

    def _stop_uplink(self) -> None:
        self._uplink_open = False
        task, self._uplink_task = self._uplink_task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        self.dispatcher.on_audio_level(0.0)

    async def _send_text(self, msg) -> bool:
        if self.ws is None:
            return False
        try:
            await self.ws.send(encode(msg))
            return True
        except ConnectionClosed:
            log.warning("Не отправлено %s: соединение закрыто", msg.type)
            return False

    async def _send_phrase(self, duration_s: float) -> None:
        """Тестовая фраза в реальном темпе вместо микрофона, затем listen stop."""
        loop = asyncio.get_running_loop()
        frame_s = self.config.frame_ms / 1000
        due = loop.time()
        for packet, level in self._uplink_src.frames(duration_s):
            if not await self.send_audio(packet):
                return
            self.dispatcher.on_audio_level(level)
            due += frame_s
            await asyncio.sleep(max(0.0, due - loop.time()))
        self._uplink_task = None
        await self.listen_stop()

    async def _send_mic(self) -> None:
        """Фраза с микрофона: кадр PCM -> Opus -> сервер, пока не нажмут стоп или не выйдет max_talk_s.
        Микрофон открыт только на время фразы (полудуплекс: во время ответа он закрыт)."""
        cfg = self.config
        mic = AudioCapture(capture_command(cfg.capture, UPLINK_SAMPLE_RATE),
                           self._mic_encoder.frame_bytes)
        frames_left = int(cfg.max_talk_s * 1000 / cfg.frame_ms)
        try:
            await mic.start()
            while frames_left > 0:
                pcm = await mic.read_frame()
                if pcm is None:
                    self._warn.warning("mic", "Микрофон не отдаёт звук — фраза завершена")
                    break
                pcm = apply_gain(pcm, cfg.mic_gain)
                if not await self.send_audio(self._mic_encoder.encode(pcm)):
                    return
                self.dispatcher.on_audio_level(pcm_level(pcm))
                frames_left -= 1
        except AudioDeviceError as exc:
            self._warn.warning("mic", "Микрофон недоступен: %s", exc)
        finally:
            await asyncio.shield(mic.stop())
        self._uplink_task = None
        await self.listen_stop()

    async def toggle_mute(self) -> str:
        """Режим без кнопки: выключить/включить микрофон (сервер перестаёт получать звук совсем)."""
        if not self.config.hands_free:
            return "ignored"
        self.muted = not self.muted
        if self.status is not None:
            self.status.set_speech("")
        set_muted = getattr(self.dispatcher.adapter, "set_muted", None)
        if set_muted is not None:
            set_muted(self.muted)
        log.info("Микрофон %s пользователем", "выключен" if self.muted else "включён")
        if not self.connected:
            return "muted" if self.muted else "unmuted"
        if self.muted:
            task, self._stream_task = self._stream_task, None
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            await self._send_text(Listen(self.session_id, ListenState.STOP))
            self.dispatcher.adapter.set_caption("Микрофон выключен")
            return "muted"
        self.dispatcher.adapter.set_caption("Микрофон включён")
        self._stream_task = self._spawn(self._stream_mic())
        return "unmuted"

    async def _stream_mic(self) -> None:
        """Режим без кнопки: микрофон открыт постоянно, кадры идут на сервер; фразы режет сервер (VAD).
        Без подавления эха (barge_in=False) во время ответа и ECHO_TAIL_S после него кадры не шлём."""
        cfg = self.config
        if not await self._send_text(Listen(self.session_id, ListenState.START, ListenMode.REALTIME)):
            return
        try:
            while True:
                mic = AudioCapture(capture_command(cfg.capture, UPLINK_SAMPLE_RATE),
                                   self._mic_encoder.frame_bytes)
                try:
                    await mic.start()
                    if self.status is not None:
                        self.status.set_mic_live(True)
                    while True:
                        pcm = await mic.read_frame()
                        if pcm is None:
                            break
                        state = self.state
                        if self._block_echo(pcm):
                            continue
                        if self.ws is None or self.session_id is None:
                            return
                        pcm = apply_gain(pcm, cfg.mic_gain)
                        try:
                            await self.ws.send(self._mic_encoder.encode(pcm))
                        except ConnectionClosed:
                            return
                        self.stats.audio_out += 1
                        if state is S.LISTENING:
                            self.dispatcher.on_audio_level(pcm_level(pcm))
                except AudioDeviceError as exc:
                    self._warn.warning("mic", "Микрофон недоступен: %s", exc)
                finally:
                    await asyncio.shield(mic.stop())
                    if self.status is not None:
                        self.status.set_mic_live(False)
                self._warn.warning("mic-retry", "Микрофон не отдаёт звук — новая попытка через %.0f с",
                                   MIC_RETRY_S)
                await asyncio.sleep(MIC_RETRY_S)
        finally:
            self._stream_task = None

    async def _measure_rtt(self, ws: ClientConnection) -> None:
        loop = asyncio.get_running_loop()
        while True:
            started = loop.time()
            try:
                pong = await ws.ping()
                await asyncio.wait_for(pong, RTT_TIMEOUT_S)
                self.status.set_server_rtt((loop.time() - started) * 1000)
            except (ConnectionClosed, asyncio.TimeoutError):
                self.status.set_server_rtt(None)
            await asyncio.sleep(RTT_INTERVAL_S)


def _describe(exc: BaseException) -> str:
    text = str(exc)
    return f"{exc.__class__.__name__}: {text}" if text else exc.__class__.__name__


class NetThread:
    """Поток с asyncio-циклом для VasyaClient. Методы — из любого потока (главного, сигналов)."""

    def __init__(self, client: VasyaClient) -> None:
        self.client = client
        self.loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._main, name="vasya-net", daemon=True)

    def start(self) -> None:
        self._thread.start()
        self._ready.wait(5)

    def _main(self) -> None:
        asyncio.run(self._run())

    async def _run(self) -> None:
        self.loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        self._ready.set()
        main = asyncio.create_task(self.client.run(self._stop))
        stopper = asyncio.create_task(self._stop.wait())
        await asyncio.wait({main, stopper}, return_when=asyncio.FIRST_COMPLETED)
        stopper.cancel()
        if not main.done():
            # закрытие сессии штатно; зависшее подключение/рукопожатие — отменяем
            try:
                await asyncio.wait_for(asyncio.shield(main), 3.0)
            except asyncio.TimeoutError:
                main.cancel()
        results = await asyncio.gather(main, return_exceptions=True)
        if isinstance(results[0], Exception):
            log.error("Сетевой поток упал", exc_info=results[0])

    def submit(self, factory: Callable[[], Awaitable[Any]]):
        """Выполнить корутину в цикле клиента; без цикла — None (команда отброшена)."""
        if self.loop is None or self.loop.is_closed():
            return None
        try:
            return asyncio.run_coroutine_threadsafe(factory(), self.loop)
        except RuntimeError:
            return None

    def talk(self) -> None:
        self.submit(self.client.talk)

    def ask(self) -> None:
        self.submit(self.client.ask)

    def mute(self) -> None:
        self.submit(self.client.toggle_mute)

    def stop(self, timeout: float = 5.0) -> None:
        if self.loop is not None and self._stop is not None and not self.loop.is_closed():
            try:
                self.loop.call_soon_threadsafe(self._stop.set)
            except RuntimeError:
                pass
        self._thread.join(timeout)
