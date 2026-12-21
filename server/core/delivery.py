"""Состояние воспроизведения одного ответа. Таймером владеет контроллер."""
from __future__ import annotations

from dataclasses import dataclass, field

from protocol import Custom


@dataclass
class Delivery:
    request_id: int
    user: str
    negotiated: bool
    state: str = "generated"
    sentences: list[str] = field(default_factory=list)
    confirmed: int = 0
    stopped: bool = False

    def acknowledge(self, message: Custom) -> bool:
        fields = message.payload
        number = fields.get("sentence_id")
        if (self.negotiated and message.namespace == "playback" and message.event == "played"
                and type(fields.get("version")) is int and fields["version"] == 1
                and fields.get("request_id") == str(self.request_id)
                and type(number) is int and self.confirmed < number <= len(self.sentences)):
            self.confirmed = number
            return True
        return False

    def finish(self, state: str, reason: str) -> tuple[list[str], dict]:
        self.state = state
        count = self.confirmed
        if not self.negotiated and state == "completed":
            count = len(self.sentences)
        return self.sentences[:count], {
            "state": state, "reason": reason, "sent": len(self.sentences),
            "confirmed": self.confirmed if self.negotiated else None,
            "delivery": "playback_v1" if self.negotiated else "unknown",
        }
