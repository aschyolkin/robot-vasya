"""Метки воспроизведения одного ответа. Не сохраняем текст или звук."""

from __future__ import annotations

import logging
import re
import time
from collections import deque

from protocol import Custom

from .audio import DownlinkMeter, MAX_QUEUED_FRAMES
from .audio_io import AudioPlayback

log = logging.getLogger(__name__)


class PlaybackReport:
    def __init__(self, meter: DownlinkMeter, player: AudioPlayback, dropped: int) -> None:
        self.meter = meter
        self.player = player
        self.started = time.monotonic()
        self.request_id: str | None = None
        self._dropped = dropped
        self._lost = player.dropped
        self._errors = player.errors
        self._skipped = meter.skipped
        self._last_frame = self._first_frame = meter.frames
        self._sentence = 0
        self._ends: deque[tuple[int, int]] = deque()
        meter.peak_delay_ms = 0.0
        player.peak_queue = player.queue_size

    def marker(self, msg: Custom) -> None:
        version = msg.payload.get("version")
        request_id = msg.payload.get("request_id")
        if type(version) is not int or version != 1:
            return
        if msg.event == "start" and self.request_id is None and self.meter.frames == self._first_frame:
            if isinstance(request_id, str) and re.fullmatch(r"[0-9]{1,20}", request_id):
                self.request_id = request_id
            return
        if msg.event != "sentence_end" or not self.request_id or request_id != self.request_id:
            return
        index = msg.payload.get("sentence_id")
        if (type(index) is int and index == self._sentence + 1 and self.meter.frames > self._last_frame
                and len(self._ends) < MAX_QUEUED_FRAMES):
            self._sentence = index
            self._last_frame = self.meter.frames
            self._ends.append((self._last_frame, index))

    def played(self, session_id: str, completed: int, dropped: int) -> list[Custom]:
        if (dropped != self._dropped or self.player.dropped != self._lost
                or self.player.errors != self._errors or not self.player.healthy):
            return []
        messages = []
        while self._ends and self._ends[0][0] <= completed:
            _, index = self._ends.popleft()
            messages.append(Custom(session_id, {
                "namespace": "playback", "event": "played", "version": 1,
                "request_id": self.request_id, "sentence_id": index,
            }))
        return messages

    def record(self, session_id: str, outcome: str, dropped: int, abort_ms: float | None) -> None:
        log.info("playback session_id=%s request_id=%s outcome=%s elapsed_ms=%.1f frames=%d "
                 "queue_peak=%d estimated_delay_peak_ms=%.1f dropped=%d skipped_levels=%d "
                 "player_errors=%d abort_to_exit_ms=%s",
                 session_id, self.request_id or "-", outcome, (time.monotonic() - self.started) * 1000,
                 self.meter.frames - self._first_frame, self.player.peak_queue, self.meter.peak_delay_ms,
                 dropped - self._dropped + self.player.dropped - self._lost,
                 self.meter.skipped - self._skipped, self.player.errors - self._errors,
                 "-" if abort_ms is None else round(abort_ms, 1))
