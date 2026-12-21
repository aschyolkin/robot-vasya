"""Диалог одной сессии: принимает сообщения/аудио клиента, ведёт конвейер ASR -> LLM -> TTS.

Единственное место, где меняется ServerState. Транспорт абстрагирован (send_text/send_bytes),
поэтому контроллер тестируется без сети. Ресурсы ограничены: один конвейер на сессию, PCM-буфер
не длиннее max_utterance_s, частота кадров — token bucket. Аудио и текст пользователя в лог не пишутся.
"""

from __future__ import annotations

import asyncio
import collections
import logging
import time
from typing import Any, Awaitable, Callable

from protocol import (Abort, Alert, ClientHello, Custom, Direction, Listen, ListenMode,
                      ListenState, Mcp, ProtocolError, Stt, Tts, TtsState, Unknown, decode,
                      encode)
from protocol.audio import (DOWNLINK_SAMPLE_RATE, MAX_OPUS_PACKET_BYTES, UPLINK_SAMPLE_RATE)

from ..mcp.device_client import DeviceMcpClient, McpCallError
from ..protocol.opus import OpusDecoder, OpusEncoder, OpusError
from ..protocol.xiaozhi_v1 import CLOSE_BAD_DATA, CLOSE_POLICY
from ..services.providers import Providers, Reply, Turn
from ..services.asr_stream import SpeechInput, Utterance
from ..services.timing import TurnTiming
from ..services.speech_output import SpeechCache
from ..services.secrets_filter import redact
from ..services.speech_markup import plain_text
from ..services.speaker import Embedder, VoiceLock
from ..services.vad import Vad
from ..storage import Store
from .history_io import HistoryIO
from .delivery import Delivery
from .handsfree import HandsFreeMixin, MAX_HEARD_QUEUE, WAKE_ACKS
from .speech_pipeline import SpeechPipelineMixin
from .tool_loop import CANCELLED_REPLY, EXPIRED_REPLY, ToolLoopMixin, yes_or_no
from .vision_commands import PendingVision
from ..services.vision import VisionClient
from ..tools.registry import PendingConfirmation, ToolRegistry
from .config import Settings
from .state_machine import ServerEvent, ServerState, next_state

log = logging.getLogger(__name__)

SendText = Callable[[str], Awaitable[None]]
SendBytes = Callable[[bytes], Awaitable[None]]

EMPTY_REPLY = Reply("confused", ["Не расслышал. Повтори, только внятно."])
ERROR_ALERT = ("Ошибка", "Сервер не смог ответить, попробуй ещё раз", "sad")
CACHEABLE = tuple(r.sentences[0] for r in (*WAKE_ACKS, EMPTY_REPLY, EXPIRED_REPLY))


class SessionClose(Exception):
    """Сессию нужно закрыть с этим кодом WebSocket."""

    def __init__(self, code: int, reason: str) -> None:
        super().__init__(reason)
        self.code, self.reason = code, reason


class DialogController(HandsFreeMixin, SpeechPipelineMixin, ToolLoopMixin):
    def __init__(self, session_id: str, hello: ClientHello, providers: Providers,
                 settings: Settings, send_text: SendText, send_bytes: SendBytes,
                 clock: Callable[[], float] = time.monotonic, *,
                 tools: ToolRegistry | None = None,
                 server_info: Callable[[], dict[str, Any]] | None = None,
                 device_id: str = "", client_id: str = "", store: Store | None = None,
                 redact_secrets: tuple[str, ...] = (),
                 vad_factory: Callable[[], Vad] | None = None,
                 speaker: Embedder | None = None, wake_detector=None,
                 vision: VisionClient | None = None) -> None:
        self.session_id = session_id
        self.vision = vision
        self._camera_preview = hello.features.get("camera_preview") is True
        self._visual_topic = ""
        self._visual_until = 0.0
        self._scene_at: float | None = None
        self._animation = hello.features.get("animation") is True
        self._playback = hello.features.get("playback") is True
        self._interruption = self._animation or self._playback or hello.features.get("interruption") is True
        self._delivery: Delivery | None = None
        self._delivery_timer: asyncio.TimerHandle | None = None
        self.timing = TurnTiming(clock, settings.timing)
        self._input = SpeechInput(providers.asr, pre_roll_ms=max(1000, settings.barge_in_ms + 500),
                                  detector=wake_detector)
        self._cache = providers.speech_cache or SpeechCache(
            settings.tts_cache_bytes, settings.tts_profile, CACHEABLE)
        self._sentence_id = 0
        # режим «без кнопки» (server/04): клиент шлёт звук постоянно, фразы режет VAD
        self._vad_factory = vad_factory
        self._wake_monitor = None
        self._speaker = speaker                # не None — после «Вася» слушаем только голос позвавшего
        self._voice = VoiceLock(settings.speaker_threshold)   # отпечаток только в памяти, пока открыто окно
        self._vad: Vad | None = None           # не None — режим включён (listen start mode=realtime)
        self._attention_until = 0.0            # до этого момента фразы принимаются без «Вася»
        self._accept_next = False              # следующая фраза — продолжение (перебил ответ)
        self._speech_since: float | None = None
        self._barge_frames = 0                 # подряд кадров с речью во время ответа
        self._probe: object | None = None
        self._finished_probe: bytes | None = None
        self._probe_pcm = bytearray()
        self._next_probe_ms = max(600, settings.barge_in_ms)
        self._heard: collections.deque[tuple[Utterance, float, float]] = collections.deque(maxlen=MAX_HEARD_QUEUE)
        self._hear_task: asyncio.Task[None] | None = None
        self._side_tasks: set[asyncio.Task[None]] = set()
        self._attention_timer: asyncio.TimerHandle | None = None
        self._face = "idle"
        self.device_id, self.client_id = device_id, client_id
        self.store = store
        self._redact_secrets = redact_secrets
        self._tools_used: list[str] = []
        self.providers = providers
        self.settings = settings
        self._send_text, self._send_bytes = send_text, send_bytes
        self._clock = clock
        self.state = ServerState.IDLE
        self.mode = ListenMode.MANUAL
        self.frame_ms = hello.audio_params.frame_duration
        self.created_at = clock()
        self.last_activity = self.created_at
        self.request_id = 0
        self._abort_version = 0
        self.stats = {"audio_in": 0, "audio_dropped": 0, "bad_frames": 0, "bad_messages": 0,
                      "audio_out": 0, "heard": 0, "ignored": 0, "other_voice": 0, "barge_in": 0,
                      "played": 0, "playback_timeouts": 0,
                      "interrupt_rejected": 0, "interrupt_recheck_rejected": 0,
                      "interrupt_empty_asr": 0, "interrupt_accepted": 0,
                      "voice_too_short": 0, "voice_errors": 0, "followup_voice_rejected": 0}
        if vision is not None:
            vision.stats = self.stats
        self._decoder: OpusDecoder | None = OpusDecoder(UPLINK_SAMPLE_RATE)
        self._encoder: OpusEncoder | None = OpusEncoder(DOWNLINK_SAMPLE_RATE, self.frame_ms)
        self._pcm = bytearray()
        self._pcm_limit = int(UPLINK_SAMPLE_RATE * 2 * settings.max_utterance_s)
        self._bad_in_row = 0
        self._tokens = float(settings.frame_burst)
        self._tokens_at = clock()
        self._task: asyncio.Task[None] | None = None
        self._speaking = False   # отправлен tts start без tts stop
        # инструменты (server/06)
        self.tools = tools
        self._server_info = server_info or (lambda: {})
        self.device: DeviceMcpClient | None = None
        if hello.features.get("mcp") is True:
            self.device = DeviceMcpClient(self._send_mcp, timeout_s=settings.mcp_timeout_s)
        self._mcp_task: asyncio.Task[None] | None = None
        self._pending: PendingConfirmation | PendingVision | None = None
        self._pending_text = ""
        # контекст диалога для LLM (в памяти; в БД — только если включена история, server/09)
        self._history: collections.deque[Turn] = collections.deque(maxlen=settings.llm_history_turns)

        self._history_io = HistoryIO(store, device_id, client_id, session_id, settings, self._history)

    async def restore(self) -> None:
        await self._history_io.restore()

    def start(self) -> None:
        """После hello загружаем контекст параллельно с подготовкой устройства."""
        self._history_io.start()
        if self.device is not None:
            self._mcp_task = asyncio.create_task(self._mcp_init(),
                                                 name=f"mcp-init-{self.session_id}")

    async def _mcp_init(self) -> None:
        try:
            await self.device.start()
        except McpCallError as exc:
            log.warning("сессия %s: MCP устройства недоступен (%s): %s", self.session_id, exc.code,
                        exc.message)

    async def _send_mcp(self, payload: dict[str, Any]) -> None:
        await self._send(Mcp(self.session_id, payload))

    # --- состояние ----------------------------------------------------------------------------

    def _go(self, event: ServerEvent) -> None:
        if event in (ServerEvent.TOOL_CALL, ServerEvent.TOOL_DONE):
            self.timing.mark("tool_start" if event is ServerEvent.TOOL_CALL else "tool_end")
        new = next_state(self.state, event)
        if new is not self.state:
            log.debug("сессия %s: %s -> %s (%s)", self.session_id, self.state.value, new.value,
                      event.value)
        if self.state is ServerState.SPEAKING and new is not self.state:
            if (event is ServerEvent.TTS_DONE and self._finished_probe is not None):
                self._accept_next = True
                self._queue_interruption(self._finished_probe)
            elif (event is ServerEvent.TTS_DONE and self._speaker is not None
                    and self._barge_frames and self._vad is not None and self._vad.speech):
                self._accept_next = True
                self._speech_since = self._clock()
            finished = self._finished_probe if event is ServerEvent.ABORT and self._accept_next else None
            self._reset_probe()
            self._finished_probe = finished
        self.state = new

    @property
    def busy(self) -> bool:
        return self._task is not None and not self._task.done()

    # --- вход от клиента ----------------------------------------------------------------------

    async def handle_text(self, raw: str) -> None:
        self.last_activity = self._clock()
        try:
            msg = decode(raw, Direction.CLIENT_TO_SERVER)
        except ProtocolError as exc:
            self.stats["bad_messages"] += 1
            log.warning("сессия %s: битое сообщение: %s", self.session_id, exc)
            return
        if isinstance(msg, Unknown):
            log.warning("сессия %s: неподдерживаемый тип %r — игнор", self.session_id, msg.type)
            return
        if isinstance(msg, ClientHello):
            log.warning("сессия %s: повторный hello — игнор", self.session_id)
            return
        if msg.session_id != self.session_id:
            log.warning("сессия %s: чужой session_id в %s — игнор", self.session_id, msg.type)
            return
        if isinstance(msg, Listen):
            await self._on_listen(msg)
        elif isinstance(msg, Abort):
            await self.abort(msg.reason or "client")
        elif isinstance(msg, Mcp):
            if self.device is not None:
                self.device.handle(msg.payload)
            else:
                log.warning("сессия %s: mcp от клиента без features.mcp — игнор", self.session_id)
        elif isinstance(msg, Custom):
            self._played(msg)

    async def _on_listen(self, msg: Listen) -> None:
        if msg.state is ListenState.START and msg.mode is ListenMode.REALTIME:
            self._handsfree_on()
        elif msg.state is ListenState.STOP and self._vad is not None:
            self._handsfree_off("listen stop")
        elif msg.state is ListenState.DETECT and self._vad is not None:
            if self.state is ServerState.IDLE:           # «кнопка» в режиме без кнопки: слушаю без «Вася»
                self._open_attention()
        elif msg.state is ListenState.START:
            if self.state is not ServerState.IDLE:
                log.warning("сессия %s: listen start в %s — игнор", self.session_id,
                            self.state.value)
                return
            self._abort_version += 1
            self.timing = TurnTiming(self._clock, self.settings.timing)
            self.timing.mark("listen_start")
            self._input.reset()
            self.mode = msg.mode or ListenMode.MANUAL
            self._pcm.clear()
            self._go(ServerEvent.LISTEN_START)
        elif msg.state is ListenState.STOP:
            if self.state is ServerState.LISTENING:
                self._finish_utterance()
        elif msg.state is ListenState.DETECT:
            log.info("сессия %s: listen detect (wake word выключен до этапа 04)", self.session_id)

    def handle_audio(self, packet: bytes) -> None:
        """Один Opus-пакет. SessionClose — нарушение лимитов (вызывающий закрывает соединение)."""
        now = self._clock()
        self.last_activity = now
        if len(packet) > MAX_OPUS_PACKET_BYTES:
            raise SessionClose(CLOSE_POLICY, "opus packet too large")
        self._tokens = min(float(self.settings.frame_burst),
                           self._tokens + (now - self._tokens_at) * self.settings.max_frames_per_s)
        self._tokens_at = now
        if self._tokens < 1.0:
            raise SessionClose(CLOSE_POLICY, "audio frame rate limit")
        self._tokens -= 1.0
        if self._vad is not None:
            pcm = self._decode(packet)
            if pcm:
                self._handsfree_audio(pcm, now)
            return
        if self.state is not ServerState.LISTENING:
            self.stats["audio_dropped"] += 1   # как upstream: uplink вне LISTENING отбрасывается
            return
        pcm = self._decode(packet)
        if pcm is None:
            return
        room = self._pcm_limit - len(self._pcm)
        self._pcm += pcm[:max(0, room)]
        self._input.feed(pcm[:max(0, room)])
        if len(pcm) >= room:
            log.info("сессия %s: фраза длиннее %.0f с — завершаю приём", self.session_id,
                     self.settings.max_utterance_s)
            self._finish_utterance()

    def _decode(self, packet: bytes) -> bytes | None:
        try:
            pcm = self._decoder.decode(packet) if self._decoder else b""
        except OpusError:
            self.stats["bad_frames"] += 1
            self._bad_in_row += 1
            if self._bad_in_row >= self.settings.max_bad_frames:
                raise SessionClose(CLOSE_BAD_DATA, "too many invalid opus frames") from None
            return None
        self._bad_in_row = 0
        self.stats["audio_in"] += 1
        return pcm

    # --- режим «без кнопки»: VAD, обращение «Вася», окно диалога, перебивание (server/04) --------

    def _start_turn(self, text: str, canned: Reply | None = None, *, scene_at: float | None = None) -> None:
        self._scene_at = scene_at
        self._go(ServerEvent.LISTEN_START)
        self._go(ServerEvent.LISTEN_STOP)
        self._show("thinking")
        self._abort_version += 1
        self.request_id += 1
        self._finish_delivery("interrupted", "replaced")
        self._task = asyncio.create_task(self._pipeline(None, self.request_id, text, canned),
                                         name=f"dialog-{self.session_id}-{self.request_id}")

    def _finish_utterance(self) -> None:
        self._scene_at = self._clock()
        pcm = bytes(self._pcm)
        self._pcm.clear()   # сырое аудио не храним дольше, чем нужно ASR
        self._go(ServerEvent.LISTEN_STOP)
        self._abort_version += 1
        self.request_id += 1
        self._finish_delivery("interrupted", "replaced")
        self.timing.mark("listen_end")
        utterance = self._input.finish(pcm)
        self._task = asyncio.create_task(self._pipeline(utterance, self.request_id),
                                         name=f"dialog-{self.session_id}-{self.request_id}")

    # --- конвейер -------------------------------------------------------------------------------

    async def _transcribe(self, utterance: Utterance) -> str:
        # У live есть собственный таймаут после end. Оставляем бюджет на один recording.
        budgets = 2 if utterance.stream is not None else 1
        return await self._call(utterance.transcribe(), budgets=budgets)

    async def _call(self, coro: Awaitable, *, budgets: int = 1):
        task = asyncio.current_task()
        in_pipeline = task is self._task
        result = await asyncio.wait_for(coro, self.settings.provider_timeout_s * budgets)
        # _cancel_task снимает конвейер до cancel(). Провайдер мог подавить
        # CancelledError и вернуть результат уже отменённого запроса.
        if in_pipeline and task is not self._task:
            raise asyncio.CancelledError
        return result

    async def _pipeline(self, utterance: Utterance | None, request_id: int,
                        heard: str | None = None, canned: Reply | None = None) -> None:
        trace = self.timing
        stage = "asr"
        try:
            if heard is None:
                trace.mark("asr_start")
                text = await self._transcribe(utterance)
                trace.mark("asr_end")
            else:
                text = heard
            del utterance
            text = (text or "").strip()
            self._tools_used = []
            self._delivery = Delivery(request_id, text if canned is None else "", self._playback)
            if text:
                await self._send(Stt(self.session_id, text))
            self._go(ServerEvent.TRANSCRIBED)
            stage = "llm"
            answer = canned or (await self._think(text, request_id) if text else EMPTY_REPLY)
            stage = "speech"
            await self._speak(answer, request_id)
            await self._end_speaking()
            delivery = self._delivery
            if delivery:
                delivery.stopped = True
                if not delivery.negotiated or delivery.confirmed == len(delivery.sentences):
                    self._finish_delivery("completed", "stop")
                else:
                    self._delivery_timer = asyncio.get_running_loop().call_later(
                        10, self._finish_delivery, "failed", "ack_timeout")
            self._go(ServerEvent.TTS_DONE)
            self._face = "idle"
            self._open_attention()
            trace.mark("sent")
        except asyncio.CancelledError:
            trace.mark("interrupted")
            raise
        except Exception as exc:
            if self._task is not asyncio.current_task():
                trace.mark("interrupted")
                return
            self._finish_delivery("failed", stage)
            trace.mark("failed")
            log.error("сессия %s/%d: сбой на этапе %s: %s", self.session_id, request_id,
                      stage, exc.__class__.__name__)
            await self._fail()

    def _played(self, msg: Custom) -> None:
        delivery = self._delivery
        if delivery and delivery.acknowledge(msg):
            self.stats["played"] += 1
            self.timing.mark("played_ack")
            if delivery.stopped and delivery.confirmed == len(delivery.sentences):
                self._finish_delivery("completed", "played")

    # --- LLM и инструменты ------------------------------------------------------------------------

    def _turns(self) -> list[Turn]:
        """Последние обмены, не больше llm_history_chars символов (новые важнее старых)."""
        out: list[Turn] = []
        budget = self.settings.llm_history_chars
        for turn in reversed(self._history):
            budget -= len(turn.user) + len(turn.assistant)
            if budget < 0:
                break
            out.append(turn)
        return out[::-1]

    def _finish_delivery(self, state: str, reason: str) -> None:
        delivery, self._delivery = self._delivery, None
        if self._delivery_timer:
            self._delivery_timer.cancel()
            self._delivery_timer = None
        if reason == "ack_timeout":
            self.stats["playback_timeouts"] += 1
        if delivery is not None and state != "completed" and self._pending is not None:
            self._forget_confirmation()
        if delivery is None or not delivery.user:
            return
        sentences, meta = delivery.finish(state, reason)
        if self._tools_used:
            meta["tools"] = self._tools_used[:8]
        user = redact(delivery.user, self._redact_secrets)
        answer = redact(" ".join(plain_text(s) for s in sentences), self._redact_secrets)
        if user and answer:
            self._history.append(Turn(user[:500], answer[:800]))
        self._history_io.enqueue(user, answer, meta)

    async def _fail(self) -> None:
        self._go(ServerEvent.FAIL)
        try:
            await self._send(Alert(self.session_id, *ERROR_ALERT))
            await self._end_speaking()
        finally:
            self._go(ServerEvent.RECOVER)
            self._face = "idle"

    async def _send(self, message) -> None:
        await self._send_text(encode(message))

    # --- отмена и закрытие ------------------------------------------------------------------------

    async def _cancel_task(self) -> None:
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001
                log.exception("сессия %s: ошибка при отмене конвейера", self.session_id)

    async def abort(self, reason: str, *, keep_confirmation: bool = False) -> None:
        if not keep_confirmation:
            self._visual_topic = ""
        self._abort_version += 1
        version = self._abort_version
        was = self.state
        self._finish_delivery("interrupted", "barge_in" if reason == "barge-in" else "abort")
        hearing = None
        if reason != "barge-in":
            self._input.reset()
            self._clear_heard()
            if self._hear_task:
                hearing, self._hear_task = self._hear_task, None
                hearing.cancel()
        await self._cancel_task()
        if hearing is not None:
            await asyncio.gather(hearing, return_exceptions=True)
        if version != self._abort_version or self.state is ServerState.DISCONNECTED:
            return
        self._pcm.clear()
        self._go(ServerEvent.ABORT)
        if not keep_confirmation:
            self._forget_confirmation()
        log.info("сессия %s: abort (%s) в %s", self.session_id, reason[:32], was.value)
        if self._speaking:
            self._speaking = False
            await self._send(Tts(self.session_id, TtsState.STOP, interrupted=self._interruption))
        if version != self._abort_version:
            return
        self._face = "idle"
        if self._vad is not None:
            if reason == "barge-in":
                self._open_attention()         # перебили — слушаем продолжение
            else:
                self._vad.reset()
                if self._wake_monitor:
                    self._wake_monitor.reset()
                self._clear_heard()
                self._accept_next, self._speech_since = False, None

    async def close(self) -> None:
        """Обрыв/закрытие: отменить задачи, очистить буферы, освободить Opus. Повторно — безопасно."""
        self._abort_version += 1
        self._finish_delivery("interrupted", "disconnect")
        self._go(ServerEvent.DISCONNECT)
        hearing = self._hear_task
        self._handsfree_off("close")
        tasks = list(self._side_tasks)
        if hearing is not None:
            tasks.append(hearing)
        for task in tasks:
            task.cancel()
        self._forget_confirmation()
        if self.device is not None:
            self.device.close()
        mcp_task, self._mcp_task = self._mcp_task, None
        if mcp_task is not None and not mcp_task.done():
            mcp_task.cancel()
            tasks.append(mcp_task)
        await self._cancel_task()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._pcm.clear()
        self._speaking = False
        await self._history_io.close()
        for codec in (self._decoder, self._encoder):
            if codec is not None:
                codec.close()
        self._decoder = self._encoder = None
        self.timing.events.clear()

    def _forget_confirmation(self) -> None:
        self._pending, self._pending_text = None, ""
        if self.tools is not None:
            self.tools.drop_confirmations(self.session_id)

    async def wait_idle(self) -> None:
        """Для тестов: дождаться завершения текущего конвейера."""
        if self._task is not None:
            await asyncio.shield(self._task)
