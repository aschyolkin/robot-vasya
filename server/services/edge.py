"""Детекторы Васи в режиме ожидания и ранний конец по согласованию с Silero."""
from __future__ import annotations

import logging
from pathlib import Path

from .vad import Vad, VadSegment

log = logging.getLogger(__name__)


def count(stats: dict, name: str) -> None:
    stats[name] = stats.get(name, 0) + 1


class WakeMonitor:
    """Отдельный экземпляр на сессию. При сбое разрешаем распознать фразу."""

    def __init__(self, settings, stats: dict) -> None:
        from .edge_models import GigaWake, LiveWake

        self.mode = settings.wake_mode
        self.stats = stats
        root = Path(settings.edge_dir)
        self.models = {}
        for name, cls, threshold in (("gigaedge", GigaWake, settings.wake_gigaedge),
                                     ("livekit", LiveWake, settings.wake_livekit)):
            if self.mode in ("shadow", name):
                try:
                    self.models[name] = (cls(root), threshold)
                except Exception as exc:
                    self._error(name, exc)
        self._hits = {}
        self._active = False
        self._dirty = False

    def _error(self, name: str, exc: Exception) -> None:
        count(self.stats, f"wake_{name}_errors")
        log.warning("Отключён детектор %s, используем ASR (%s)", name, type(exc).__name__)
        self.models.pop(name, None)

    def reset(self) -> None:
        self._hits.clear()
        self._active = False
        if self._dirty:
            for name, (net, _) in list(self.models.items()):
                try:
                    net.reset()
                except Exception as exc:
                    self._error(name, exc)
            self._dirty = False

    def feed(self, pcm: bytes, speech: bool, finished: bool) -> dict[str, bool]:
        self._dirty = True
        # До старта Silero сохраняем только последние 500 мс. После старта
        # учитываем имя в любой части фразы, включая завершающую паузу.
        self._active |= speech or finished
        for name, (net, threshold) in list(self.models.items()):
            try:
                if net.feed(pcm) > threshold:
                    self._hits[name] = 16000
                elif not self._active:
                    self._hits[name] = max(0, self._hits.get(name, 0) - len(pcm))
            except Exception as exc:
                self._error(name, exc)
        if not finished:
            return {}
        hits = {name: self._hits.get(name, 0) > 0 for name in self.models}
        self.reset()
        return hits

    def allow(self, hits: dict[str, bool]) -> bool:
        if self.mode == "shadow" or hits.get(self.mode, True):
            return True
        count(self.stats, "wake_filtered")
        return False

    def compare(self, hits: dict[str, bool], wake: bool) -> None:
        for name, triggered in hits.items():
            verdict = ("hit" if triggered else "miss") if wake else ("extra" if triggered else "quiet")
            count(self.stats, f"wake_{name}_{verdict}")


class EndpointVad:
    """Silero удерживает полную фразу до штатной границы или подтверждения EOU."""

    def __init__(self, normal: Vad, early: Vad, endpoint, threshold: float, stats: dict) -> None:
        self.normal = normal
        self.early = early
        self.endpoint = endpoint
        self.threshold = threshold
        self.stats = stats
        self.enabled = True
        self._total = self._normal_origin = self._resume_after = 0
        self._clear()

    @property
    def speech(self) -> bool:
        return self.normal.speech

    def _clear(self) -> None:
        self._candidate = None
        self._hint = 0
        self._resumed = False
        self._early_origin = self._total
        if self.endpoint is not None:
            try:
                self.early.reset()
                self.endpoint.reset()
            except Exception as exc:
                self._disable(exc)

    def _disable(self, exc: Exception) -> None:
        count(self.stats, "eou_errors")
        log.warning("EOU отключён, используем Silero (%s)", type(exc).__name__)
        self.endpoint = None

    def reset(self) -> None:
        self._total = self._normal_origin = self._resume_after = 0
        self.normal.reset()
        self._clear()

    def accept(self, pcm: bytes) -> list[bytes]:
        self._total += len(pcm) // 2
        normal = self.normal.accept(pcm)
        for segment in normal:
            if isinstance(segment, VadSegment):
                segment.start_sample += self._normal_origin
        if not self.enabled or self.endpoint is None:
            return normal
        if normal:
            count(self.stats, "eou_silero")
            self._clear()
            return normal
        try:
            short = self.early.accept(pcm)
            if self.endpoint.feed(pcm) >= self.threshold:
                self._hint = 4800  # Подтверждение можно ждать ещё 150 мс.
            else:
                self._hint = max(0, self._hint - len(pcm))
            if short:
                self._resumed |= self._candidate is not None or len(short) != 1
                self._candidate = short[0]
            if self._candidate is not None:
                self._resumed |= self.early.speech
                if self._hint and not self._resumed and self.normal.speech:
                    segment = self._candidate
                    if isinstance(segment, VadSegment):
                        segment.start_sample += self._early_origin
                    self.normal.reset()
                    self._normal_origin = self._total
                    self._clear()
                    count(self.stats, "eou_early")
                    return [segment]
        except Exception as exc:
            self._disable(exc)
        return []

    def bypass(self, value: bool) -> None:
        # После ответа Silero может ещё накапливать перебивание. Ждём
        # окончания фразы и учитываем задержку обнаружения её начала.
        if value or (not self.enabled and self.normal.speech):
            self._resume_after = self._total + 8000
        if not value and not self.enabled and self._total < self._resume_after:
            return
        if self.enabled == value:
            self.enabled = not value
            self._clear()


def with_endpoint(normal: Vad, settings, stats: dict) -> Vad:
    from .edge_models import EdgeEndpoint
    from .vad import SherpaVad, VadConfig

    try:
        if settings.vad_silence_ms <= 660 or settings.vad_adaptive_ms:
            raise ValueError("Нужен обычный Silero с паузой более 660 мс")
        early = SherpaVad(VadConfig(Path(settings.vad_model), threshold=settings.vad_threshold,
                                   silence_ms=660, max_speech_s=min(25, settings.max_utterance_s)))
        return EndpointVad(normal, early, EdgeEndpoint(Path(settings.edge_dir)), settings.eou_threshold, stats)
    except Exception as exc:
        count(stats, "eou_errors")
        log.warning("EOU недоступен, используем Silero (%s)", type(exc).__name__)
        return normal
