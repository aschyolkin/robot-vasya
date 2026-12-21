"""Режим без кнопки. Задачи ASR, проверок голоса и таймер принадлежат сессии."""
from __future__ import annotations

import asyncio
import logging
from typing import Awaitable

from protocol import Custom, ListenMode
from protocol.audio import UPLINK_SAMPLE_RATE

from ..services.asr_stream import Utterance
from ..services.edge import EndpointVad, WakeMonitor, with_endpoint
from ..services.providers import Reply
from ..services.secrets_filter import redact
from ..services.timing import TurnTiming
from ..services.vad import VadSegment, find_wake_word, only_wake_word
from .state_machine import BUSY, ServerState
from .vision_commands import PendingVision, confirms_vision

log = logging.getLogger(__name__)
WAKE_ACKS = (Reply("curious", ["Ну?"]), Reply("smug", ["Чего тебе, кожаный мешок?"]),
             Reply("bored", ["Слушаю."]), Reply("curious", ["Да-да?"]))
FACE_NAMESPACE = "jarvis"  # custom-события для лица клиента (protocol_events.JARVIS_NAMESPACE)
MAX_HEARD_QUEUE = 2        # фраз, ждущих распознавания в режиме «без кнопки» (старые выкидываются)


class HandsFreeMixin:
    def _handsfree_on(self) -> None:
        if self._vad is not None:
            return
        if self._vad_factory is None:
            log.warning("сессия %s: клиент просит режим без кнопки, а VAD не настроен — игнор",
                        self.session_id)
            return
        if self.state is not ServerState.IDLE:
            log.warning("сессия %s: listen start realtime в %s — игнор", self.session_id,
                        self.state.value)
            return
        self._vad = self._vad_factory()
        if self.settings.eou_enabled:
            self._vad = with_endpoint(self._vad, self.settings, self.stats)
        if self.settings.wake_mode != "off" and self.settings.asr_mode == "recording":
            self._wake_monitor = WakeMonitor(self.settings, self.stats)
        self.mode = ListenMode.REALTIME
        log.info("сессия %s: режим без кнопки включён", self.session_id)

    def _clear_heard(self) -> None:
        while self._heard:
            self._heard.popleft()[0].cancel()

    def _handsfree_off(self, reason: str) -> None:
        self._input.reset()
        if self._vad is None:
            return
        self._vad = None
        if isinstance(self._pending, PendingVision):
            self._forget_confirmation()
        self._wake_monitor = None
        self.mode = ListenMode.MANUAL
        self._clear_heard()
        self._attention_until, self._accept_next, self._speech_since = 0.0, False, None
        self._reset_probe()
        self._voice.clear()
        self._visual_topic = ""
        if self._attention_timer is not None:
            self._attention_timer.cancel()
            self._attention_timer = None
        if self._hear_task is not None:
            self._hear_task.cancel()
            self._hear_task = None
        self._show("idle")
        log.info("сессия %s: режим без кнопки выключен (%s)", self.session_id, reason[:32])

    def _side(self, coro: Awaitable[None]) -> None:
        task = asyncio.ensure_future(coro)
        self._side_tasks.add(task)
        task.add_done_callback(self._side_tasks.discard)

    def _show(self, face: str) -> None:
        """Подсказка лицу клиента: listening (слушаю без «Вася») | thinking | idle. Состояние сервера не меняет."""
        if face == self._face or self.state is ServerState.DISCONNECTED:
            return
        self._face = face
        self._side(self._send_quiet(Custom(self.session_id, {
            "namespace": FACE_NAMESPACE, "event": "attention", "state": face})))

    def _speech_status(self, state: str) -> None:
        # Пока ASR разбирал предыдущую реплику, могла начаться следующая.
        # Не закрываем её индикатор результатом предыдущей проверки.
        if state in ("no_wake", "other_voice", "unclear", "asr_error") and (
                self._heard or self._speech_since is not None):
            return
        if self._vad is not None and self.state is not ServerState.DISCONNECTED:
            self._side(self._send_quiet(Custom(self.session_id, {
                "namespace": FACE_NAMESPACE, "event": "speech_status", "state": state})))

    async def _send_quiet(self, message) -> None:
        try:
            await self._send(message)
        except Exception:  # noqa: BLE001 — соединение уже закрыто
            pass

    def _open_attention(self) -> None:
        """Окно диалога: followup_s секунд фразы принимаются без обращения."""
        seconds = self.settings.followup_s
        if self._vad is None or seconds <= 0:
            return
        self._attention_until = self._clock() + seconds
        if isinstance(self._pending, PendingVision):
            self._attention_until = self._pending.expires_at
            seconds = max(0, self._attention_until - self._clock())
        self._show("listening")
        if self._attention_timer is not None:
            self._attention_timer.cancel()
        self._attention_timer = asyncio.get_running_loop().call_later(seconds, self._attention_check)

    def _attention_check(self) -> None:
        self._attention_timer = None
        if self._vad is None or self.state is not ServerState.IDLE:
            return
        if self._speech_since is not None or self._hear_task is not None:
            # говорят или распознаём прямо сейчас — лицо погасим, когда станет ясно, чем кончилось
            self._attention_timer = asyncio.get_running_loop().call_later(0.5, self._attention_check)
            return
        if self._clock() >= self._attention_until:
            if isinstance(self._pending, PendingVision):
                self._forget_confirmation()
            self._accept_next = False
            self._voice.clear()                   # окно закрылось — чужой отпечаток не храним
            self._visual_topic = ""
            self._show("idle")
        else:
            self._attention_timer = asyncio.get_running_loop().call_later(
                max(0.05, self._attention_until - self._clock()), self._attention_check)

    def _reset_probe(self) -> None:
        self._probe = None
        self._finished_probe = None
        self._probe_pcm.clear()
        self._next_probe_ms = max(600, self.settings.barge_in_ms)
        self._barge_frames = 0

    async def _embed_voice(self, pcm: bytes) -> tuple[list[float], float] | None:
        if isinstance(pcm, VadSegment):
            pcm = pcm.for_speaker()
        return await asyncio.to_thread(self._speaker.embed, pcm)

    async def _caller_matches(self, pcm: bytes) -> bool:
        try:
            voice = await self._embed_voice(pcm)
        except Exception as exc:
            self.stats["voice_errors"] += 1
            log.warning("Проверка перебивания: %s", type(exc).__name__)
            return False
        if voice is None:
            self.stats["voice_too_short"] += 1
            return False
        return self._voice.matches_interrupt(voice[0])

    async def _check_interruption(self, token: object, pcm: bytes, now: float, final: bool) -> None:
        matches = await self._caller_matches(pcm)
        if self._probe is not token or self.state is not ServerState.SPEAKING:
            return
        self._probe = None
        if not matches:
            self._finished_probe = None
            if final:
                self.stats["interrupt_rejected"] += 1
                self.stats["other_voice"] += 1
                self._speech_status("other_voice")
            return
        self._begin_interruption(now)
        version = self._abort_version + 1
        await self.abort("barge-in", keep_confirmation=True)
        if version == self._abort_version and self._vad is not None and self.state is ServerState.IDLE:
            if final:
                self._queue_interruption(pcm)
            elif self._finished_probe is not None:
                self._queue_interruption(self._finished_probe)
            self._finished_probe = None

    def _queue_interruption(self, pcm: bytes) -> None:
        now = self._clock()
        self._speech_since = None
        self._queue_heard(self._input.finish(pcm), now - len(pcm) / (2 * UPLINK_SAMPLE_RATE), now)
        self._start_hearing()

    def _begin_interruption(self, now: float) -> None:
        self._reset_probe()
        self.stats["barge_in"] += 1
        self._accept_next = True
        self._speech_since = now

    def _handsfree_audio(self, pcm: bytes, now: float) -> None:
        vad = self._vad
        monitor = self._wake_monitor
        if isinstance(vad, EndpointVad):
            vad.bypass(self.state is not ServerState.IDLE or self._accept_next)
        if self.state in BUSY:
            if monitor:
                monitor.reset()
            self._input.observe(pcm)
            segments = vad.accept(pcm)
            self._speech_since = None
            if self.state is not ServerState.SPEAKING or not self.settings.barge_in:
                return
            if self._accept_next and self._speaker is not None:
                # Отмена синтеза ещё идёт, а детектор уже закончил фразу.
                if segments and self._finished_probe is None:
                    self._finished_probe = segments[-1]
                return
            elapsed = self._barge_frames * self.frame_ms
            first_probe_ms = max(600, self.settings.barge_in_ms)
            if self._speaker is not None and segments and elapsed >= self.settings.barge_in_ms:
                if elapsed < first_probe_ms:  # Короткая фраза, до первой проверки не дошли.
                    self._speech_status("checking")
                self._reset_probe()
                self._probe = object()
                self._finished_probe = segments[-1]
                self._side(self._check_interruption(self._probe, segments[-1], now, True))
                return
            if not vad.speech:
                if self._barge_frames:
                    self._reset_probe()
                return
            self._barge_frames += 1
            if self._speaker is not None:
                # Проверяем начало речи, затем более длинный образец. Храним до 1,8 с.
                self._probe_pcm.extend(pcm)
                del self._probe_pcm[:-int(1.8 * 2 * UPLINK_SAMPLE_RATE)]
                if self._probe is None and elapsed + self.frame_ms >= self._next_probe_ms:
                    if self._next_probe_ms == first_probe_ms:
                        self._speech_status("checking")
                    self._next_probe_ms += 480
                    self._probe = object()
                    self._side(self._check_interruption(self._probe, bytes(self._probe_pcm), now, False))
            elif elapsed + self.frame_ms >= self.settings.barge_in_ms:
                self._begin_interruption(now)
                self._side(self.abort("barge-in", keep_confirmation=True))
            return
        if self.state is not ServerState.IDLE:
            return
        start = self._speech_since if self._speech_since is not None else now
        attentive = self._accept_next or start <= self._attention_until or self._pending is not None
        if self._accept_next and self._speaker is not None:
            # До проверки всей фразы не отправляем звук даже в потоковый ASR.
            segments = [self._input.finish(raw) for raw in vad.accept(pcm)]
        else:
            segments = self._input.accept(vad, pcm, require_wake=not attentive)
        if monitor:
            if attentive:
                monitor.reset()
            else:
                hits = monitor.feed(pcm, vad.speech, bool(segments))
                if len(segments) == 1:
                    segments[0].wake_hits = hits
        if vad.speech:
            if self._speech_since is None:
                self._speech_since = now
                self._speech_status("hearing")
        for segment in segments:
            started = self._speech_since if self._speech_since is not None else now
            self._speech_since = now if vad.speech else None
            self._queue_heard(segment, started, now)
        if not vad.speech and not segments:
            self._speech_since = None
        self._start_hearing()

    def _queue_heard(self, segment: Utterance, started: float, now: float) -> None:
        self._speech_status("recognizing")
        if len(self._heard) == MAX_HEARD_QUEUE:
            self._heard.popleft()[0].cancel()
        self._heard.append((segment, started, now))

    def _start_hearing(self) -> None:
        if self._heard and self._hear_task is None:
            self._hear_task = asyncio.create_task(self._hear(), name=f"hear-{self.session_id}")

    async def _hear(self) -> None:
        """Распознать услышанные фразы и решить, обращались ли к Васе. Чужая речь нигде не остаётся."""
        try:
            while self._heard and self._vad is not None:
                utterance, started, ended = self._heard.popleft()
                pcm = utterance.pcm
                trace = TurnTiming(self._clock, self.settings.timing)
                trace.start = started
                trace.mark("vad_start", started)
                trace.mark("vad_end", ended)
                self.stats["heard"] += 1
                interrupted = self._accept_next
                attentive = interrupted or started <= self._attention_until or self._pending is not None
                monitor = self._wake_monitor
                if not attentive and monitor and not monitor.allow(utterance.wake_hits):
                    self._speech_status("no_wake")
                    utterance.cancel()
                    continue
                if self.settings.followup_s <= 0:
                    self._accept_next = False
                if interrupted and self._speaker is not None:
                    # Строго проверяем только сегмент, начатый во время ответа.
                    # Его отказ или ошибка ASR не должны блокировать новое «Вася».
                    self._accept_next = False
                    trace.mark("speaker_start")
                    if not await self._caller_matches(pcm):
                        self.stats["interrupt_recheck_rejected"] += 1
                        self.stats["other_voice"] += 1
                        self._speech_status("other_voice")
                        utterance.cancel()
                        continue
                    if self._hear_task is not asyncio.current_task():
                        return
                    trace.mark("speaker_end")
                try:
                    trace.mark("asr_start")
                    text = await self._transcribe(utterance)
                    trace.mark("asr_end")
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    if self._hear_task is not asyncio.current_task():
                        return
                    log.error("сессия %s: ASR в режиме без кнопки: %s", self.session_id,
                              exc.__class__.__name__)
                    self._speech_status("asr_error")
                    del pcm
                    continue
                if self._hear_task is not asyncio.current_task():
                    return
                text = (text or "").strip()
                if monitor and not attentive:
                    monitor.compare(utterance.wake_hits, find_wake_word(text))
                if interrupted and not text:
                    self.stats["interrupt_empty_asr"] += 1
                if not text and self.state is ServerState.IDLE:
                    self._speech_status("unclear")
                if not text or self._vad is None or self.state is not ServerState.IDLE:
                    del pcm
                    continue
                attentive = (interrupted or started <= self._attention_until
                             or self._pending is not None)
                wake = find_wake_word(text)
                dur = len(pcm) / (2 * UPLINK_SAMPLE_RATE)
                if not attentive and not wake:
                    self._speech_status("no_wake")
                    self.stats["ignored"] += 1            # не нам: текст не логируем и не храним
                    self._debug_text(text, dur, "нет обращения", pcm)
                    del pcm
                    continue
                if isinstance(self._pending, PendingVision) and confirms_vision(text) and self._speaker:
                    # Обращение «Вася» не меняет владельца подтверждения.
                    matched = interrupted or await self._caller_matches(pcm)
                else:
                    matched = interrupted or await self._voice_ok(pcm, wake)
                if self._hear_task is not asyncio.current_task():
                    return
                if not matched:
                    self._speech_status("other_voice")
                    self.stats["other_voice"] += 1        # заговорил кто-то другой: не нам, не храним
                    self._debug_text(text, dur, "чужой голос", pcm)
                    del pcm
                    continue
                self._accept_next = False
                if interrupted:
                    self.stats["interrupt_accepted"] += 1
                self._debug_text(text, dur, "принято", pcm)
                del pcm
                self._clear_heard()
                self._input.reset()
                canned = None
                if only_wake_word(text) and self._pending is None:
                    canned = WAKE_ACKS[self.request_id % len(WAKE_ACKS)]
                self.timing = trace
                # Конец VAD уже включает паузу. Берём кадр ближе к последнему
                # слову, до ожидания распознавания речи и выбора режима.
                pause = min(0.65, self.settings.vad_silence_ms / 1000)
                self._start_turn(text, canned, scene_at=max(started, ended - pause))
                return
        finally:
            if self._hear_task is asyncio.current_task():
                self._hear_task = None

    @staticmethod
    def _head_profile(pcm: bytes) -> str:
        """Громкость (RMS) окон по 100 мс первых 1,2 с фразы — числа, не звук: видно, обрезано ли начало."""
        import array
        a = array.array("h", pcm[: UPLINK_SAMPLE_RATE * 2 * 12 // 10])
        w = UPLINK_SAMPLE_RATE // 10
        return " ".join(str(int((sum(x * x for x in a[i:i + w]) / max(1, len(a[i:i + w]))) ** 0.5))
                        for i in range(0, len(a), w))

    def _debug_text(self, text: str, dur: float, verdict: str, pcm: bytes = b"") -> None:
        """Только при VASYA_DEBUG_ASR_TEXT=1 (отладка у себя дома): что услышал ASR. По умолчанию текст не пишется."""
        if self.settings.debug_asr_text and not self.settings.timing:
            log.warning("ОТЛАДКА ASR %s: %.1f с, начало[rms/100мс] %s, %s: %s", self.session_id, dur,
                        self._head_profile(pcm), verdict, redact(text, self._redact_secrets))

    async def _voice_ok(self, pcm: bytes, wake: bool) -> bool:
        """Тот ли голос, что позвал Васю. «Вася» от любого голоса начинает диалог заново (берём его отпечаток)."""
        if self._speaker is None:
            return True
        try:
            voice = await self._embed_voice(pcm)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.error("сессия %s: отпечаток голоса: %s", self.session_id, exc.__class__.__name__)
            self._visual_topic = ""
            return True                                   # сбой проверки не должен глушить Васю
        if wake:
            if voice is None or not self._voice.matches_interrupt(voice[0]):
                self._visual_topic = ""
            self._voice.clear() if voice is None else self._voice.adopt(*voice)
            return True
        if voice is None:                                 # слишком коротко для отпечатка («да», «нет»)
            return not self._voice.verifiable or self._pending is not None
        # for_speaker сохраняет 500 мс тишины вместо фона. Они не удлиняют
        # саму реплику при выборе порога для обычного уточнения.
        seconds = voice[1]
        if isinstance(pcm, VadSegment):
            seconds -= pcm.pre_roll_bytes / (2 * UPLINK_SAMPLE_RATE)
        if not self._voice.matches(voice[0], seconds):
            self.stats["followup_voice_rejected"] += 1
            return False
        self._voice.refine(*voice)
        return True
