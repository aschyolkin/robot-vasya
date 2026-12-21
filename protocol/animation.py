"""Закрытый словарь подсказок анимации для tts.sentence_start."""

from __future__ import annotations

from typing import Any

EMOTIONS = frozenset({
    "neutral", "happy", "laugh", "sarcastic", "smug", "thinking", "curious", "surprised",
    "confused", "insight", "angry", "irritated", "disgust", "sad", "disappointed", "tired",
    "bored", "sleep", "alert", "error",
})
GESTURES = frozenset({"auto", "none", "listen", "chin", "shrug", "cross", "nod"})


def validate_hint(value: object) -> dict[str, Any] | None:
    """Модель задаёт только три поля. Идентификатор назначает сервер."""
    if not isinstance(value, dict) or value.keys() != {"emotion", "gesture", "intensity"}:
        return None
    emotion, gesture, intensity = value["emotion"], value["gesture"], value["intensity"]
    if not isinstance(emotion, str) or emotion not in EMOTIONS:
        return None
    if not isinstance(gesture, str) or gesture not in GESTURES:
        return None
    if type(intensity) not in (int, float) or not 0 <= intensity <= 1:
        return None
    return dict(value)


def validate_direction(value: object) -> dict[str, Any] | None:
    """При ошибке пропускаем подсказку, сохраняя субтитры и звук."""
    if not isinstance(value, dict) or type(value.get("id")) is not int or value["id"] < 1:
        return None
    hint = dict(value)
    sentence_id = hint.pop("id")
    if validate_hint(hint) is None:
        return None
    return {"id": sentence_id, **hint}
