"""Поток синтеза и отправка Opus. Генераторы закрываются в задаче ответа."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

from protocol import Custom, Llm, Tts, TtsState

from ..services.providers import EMOTIONS, Reply
from ..services.speech_markup import plain_text
from ..services.speech_output import prepared
from .state_machine import ServerEvent


class SpeechPipelineMixin:
    async def _sentences(self, answer: Reply | AsyncIterator[Reply]) -> AsyncIterator:
        while True:
            if isinstance(answer, Reply):
                reply = answer
            else:
                reply = await self._call(anext(answer, None))
                if reply is None:
                    self.timing.mark("llm_end")
                    return
            for i, sentence in enumerate(reply.sentences):
                if sentence and sentence.strip():
                    self.timing.first("first_sentence")
                    yield reply, i, sentence.strip()
            if isinstance(answer, Reply):
                return

    async def _speak(self, answer: Reply | AsyncIterator[Reply], request_id: int) -> list[str]:
        trace = self.timing
        delivery = self._delivery
        spoken = delivery.sentences
        self._audio_due = None

        async def synthesize(text: str) -> bytes:
            trace.mark("tts_start")
            pcm = await self._call(self._cache.get(self.providers.tts, text, trace.mark))
            trace.mark("tts_end")
            return pcm

        source = self._sentences(answer)
        output = prepared(source, synthesize, self.settings.tts_prefetch)
        try:
            async for reply, index, sentence, pcm in output:
                self._check_turn(request_id)
                if not pcm:
                    continue
                if not self._speaking:
                    self._go(ServerEvent.ANSWERED)
                    emotion = reply.emotion if reply.emotion in EMOTIONS else "neutral"
                    await self._send(Llm(self.session_id, emotion))
                    await self._send(Tts(self.session_id, TtsState.START))
                    delivery.state = "speaking"
                    self._speaking = True
                    self._go(ServerEvent.TTS_START)
                    await self._playback_event("start")
                caption = plain_text(sentence)
                direction = None
                if self._animation:
                    self._sentence_id += 1
                    direction = reply.direction_for(index, caption, self._sentence_id)
                await self._send(Tts(self.session_id, TtsState.SENTENCE_START, caption, direction))
                await self._stream(pcm, request_id)
                spoken.append(sentence)
                await self._playback_event("sentence_end", sentence_id=len(spoken))
                del pcm
            if not spoken:
                raise RuntimeError("Нет звука для отправки")
            return spoken
        finally:
            await output.aclose()
            await source.aclose()
            if not isinstance(answer, Reply):
                await answer.aclose()

    def _check_turn(self, request_id: int) -> None:
        if self.request_id != request_id or asyncio.current_task() is not self._task:
            raise asyncio.CancelledError

    async def _playback_event(self, event: str, **fields: int) -> None:
        if self._playback:
            await self._send(Custom(self.session_id, {"namespace": "playback", "version": 1,
                "event": event, "request_id": str(self.request_id), **fields}))

    async def _stream(self, pcm: bytes, request_id: int) -> None:
        """PCM 24 кГц -> Opus-кадры frame_ms, в реальном темпе (с предбуфером) или сразу."""
        enc = self._encoder
        if enc is None:
            return
        frame = enc.frame_bytes
        if len(pcm) % frame:
            pcm += b"\0" * (frame - len(pcm) % frame)
        step = self.frame_ms / 1000
        for i in range(len(pcm) // frame):
            now = self._clock()
            self._audio_due = max(self._audio_due or now, now)
            if self.settings.tts_realtime:
                delay = self._audio_due - max(0, self.settings.tts_prebuffer_frames - 1) * step - now
                await asyncio.sleep(max(0, delay))
            else:
                await asyncio.sleep(0)
            self._check_turn(request_id)
            await self._send_bytes(enc.encode(pcm[i * frame:(i + 1) * frame]))
            self._audio_due += step
            if not i:
                self.timing.first("first_audio")
                self.timing.mark("sentence_audio")
            self.stats["audio_out"] += 1

    async def _end_speaking(self) -> None:
        if not self._speaking:
            # клиент ждёт ответа в THINKING: пара start/stop возвращает его в IDLE
            await self._send(Tts(self.session_id, TtsState.START))
        await self._send(Tts(self.session_id, TtsState.STOP))
        self._speaking = False
