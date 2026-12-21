"""Диспетчер событий протокола XiaoZhi v1 -> FaceAdapter (ТЗ client/01, «Сопоставление events»).

Без сети и без pygame: сетевой клиент (client/03) или mock player (`--replay`) зовут on_*(),
диспетчер считает состояние по protocol.states и вызывает только FaceAdapter. Методы вызываются
из одного потока (поток сети/плеера); адаптер сам потокобезопасен.
"""

from __future__ import annotations

import logging

from core.states import AssistantState
from face.adapter import FaceAdapter
from protocol import (Alert, Custom, Direction, Event, InvalidTransition, Listen, ListenMode,
                      ListenState, Llm, Message, ProtocolError, Stt, Tts, TtsState, Unknown,
                      decode, event_for, transition)

log = logging.getLogger(__name__)

JARVIS_NAMESPACE = "jarvis"


class FaceEventDispatcher:
    def __init__(self, adapter: FaceAdapter, *, mode: ListenMode = ListenMode.MANUAL,
                 initial: AssistantState = AssistantState.OFFLINE) -> None:
        self.adapter = adapter
        # Сетевой клиент привязывает подсказку к очереди PCM, replay получает её сразу.
        self.defer_direction = False
        self.mode = mode
        self.state = initial
        adapter.set_state(initial)

    # --- входы ------------------------------------------------------------------------------

    def on_text(self, raw: str | bytes) -> None:
        """Text frame от сервера как есть. Битые и неизвестные — warning, сессия жива."""
        try:
            msg = decode(raw, Direction.SERVER_TO_CLIENT)
        except ProtocolError as exc:
            log.warning("Отброшен кадр от сервера: %s", exc)
            return
        self.on_message(msg, Direction.SERVER_TO_CLIENT)

    def on_message(self, msg: Message, direction: Direction) -> None:
        """Разобранное сообщение: от сервера или отправленное клиентом (listen/abort)."""
        if isinstance(msg, Unknown):
            log.warning("Неподдерживаемый тип сообщения %r — игнор", msg.type[:32])
            return
        event = event_for(msg, direction)
        if event is not None:
            self._apply(event)
        self._side_effects(msg)

    def on_disconnect(self) -> None:
        self.adapter.clear_caption(flush=True)
        self._apply(Event.DISCONNECTED)

    def on_event(self, event: Event) -> None:
        """Локальные события клиента: connect, error, recover, shutdown, disconnected."""
        if event is Event.DISCONNECTED:
            self.on_disconnect()
        else:
            self._apply(event)

    def on_audio_level(self, level: float) -> None:
        """Огибающая звука 0..1: рот в SPEAKING, индикатор громкости в LISTENING."""
        if self.state in (AssistantState.SPEAKING, AssistantState.LISTENING):
            self.adapter.set_mouth_level(level)

    # --- внутреннее -------------------------------------------------------------------------

    def _apply(self, event: Event) -> None:
        try:
            new = transition(self.state, event, self.mode)
        except InvalidTransition as exc:
            log.warning("%s — игнор", exc)
            return
        if new is not self.state:
            log.debug("Состояние %s -> %s (%s)", self.state.value, new.value, event.value)
            self.state = new
            self.adapter.set_state(new)

    def _attention(self, face: object) -> None:
        """Режим без кнопки: сервер сам решает, когда слушает (listening), думает (thinking) или ждёт
        обращения (idle). Меняется только вид лица; ответ дальше идёт обычными tts start/stop."""
        S = AssistantState
        if face == "listening":
            if self.state is S.IDLE:
                self.adapter.clear_caption(flush=True)
                self._apply(Event.LISTEN_START)
        elif face == "thinking":
            if self.state is S.IDLE:
                self._apply(Event.LISTEN_START)
            if self.state is S.LISTENING:
                self.adapter.set_mouth_level(0.0)
                self._apply(Event.LISTEN_STOP)
        elif face == "idle":
            if self.state is S.LISTENING:
                self.adapter.set_mouth_level(0.0)
                self._apply(Event.ABORT)
        else:
            log.warning("attention: неизвестное состояние — игнор")

    def _side_effects(self, msg: Message) -> None:
        a = self.adapter
        if isinstance(msg, Stt):
            a.set_caption(msg.text)
        elif isinstance(msg, Llm):
            a.set_emotion(msg.emotion)
        elif isinstance(msg, Tts):
            if msg.state is TtsState.SENTENCE_START:
                if not self.defer_direction:
                    a.set_direction(msg.direction)
                a.set_caption(msg.text)
            elif msg.state is TtsState.STOP:
                if msg.interrupted:
                    a.interrupt()
                    a.clear_caption(flush=True)
                else:
                    a.set_mouth_level(0.0)
                    a.clear_caption()
        elif isinstance(msg, Listen) and msg.state is ListenState.START:
            a.clear_caption(flush=True)
        elif msg.type == "abort":
            a.interrupt()
            a.clear_caption(flush=True)
        elif isinstance(msg, Alert):
            # как upstream: alert не меняет состояние — эмоция + текст на экране
            a.set_emotion(msg.emotion)
            a.set_caption(f"{msg.status}: {msg.message}")
        elif isinstance(msg, Custom):
            if msg.namespace == JARVIS_NAMESPACE and msg.event == "caption_clear":
                a.clear_caption()
            elif msg.namespace == JARVIS_NAMESPACE and msg.event == "attention":
                self._attention(msg.payload.get("state"))
            else:
                log.warning("Неизвестное custom-событие %r/%r — игнор",
                            (msg.namespace or "")[:32], (msg.event or "")[:32])
