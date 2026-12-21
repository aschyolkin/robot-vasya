"""Относительные монотонные метки одного хода, без содержимого реплик."""

from collections.abc import Callable


class TurnTiming:
    def __init__(self, clock: Callable[[], float], enabled: bool) -> None:
        self.clock = clock
        self.enabled = enabled
        self.start = clock()
        self.events: dict[str, list[float]] = {}

    def mark(self, event: str, at: float | None = None) -> None:
        if self.enabled:
            values = self.events.setdefault(event, [])
            if len(values) < 32:
                values.append(round(((self.clock() if at is None else at) - self.start) * 1000, 3))

    def first(self, event: str) -> None:
        if event not in self.events:
            self.mark(event)
