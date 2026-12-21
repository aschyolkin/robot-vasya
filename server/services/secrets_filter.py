"""Фильтр секретов (ТЗ server/09): пароли, ключи API, токены, платёжные данные — не в БД и не в память.

* find_secret(text) — причина отказа или None: долговременную память с секретом не сохраняем вовсе.
* redact(text) — для истории: явные секреты (ключи/токены/номера карт) вырезаются, а реплика со
  словами «пароль», «пин-код» и т. п. заменяется целиком (что именно секрет — по речи не понять).

Эвристика на регулярных выражениях, а не гарантия: распознанная речь может записать секрет словами.
Поэтому история по умолчанию выключена, а память сохраняется только после подтверждения.
"""

from __future__ import annotations

import re

REDACTED_MESSAGE = "[реплика скрыта: возможны секретные данные]"

# слова, после которых в реплике почти наверняка секрет
_KEYWORDS = re.compile(
    r"парол|password|passwd|пин[- ]?код|\bpin\b|\bcvv|\bcvc|cvv2|"
    r"токен|token|api[- ]?key|апи[- ]?ключ|ключ\w*\s+(?:api|апи|доступа)|секретн\w*\s+(?:ключ|код|слово)|"
    r"код\w*\s+из\s+смс|смс[- ]?код|одноразов\w*\s+код|кодов\w*\s+слово|"
    r"номер\w*\s+(?:банковской\s+)?карт|реквизит\w*\s+карт|срок\w*\s+действия\s+карт|"
    r"seed[- ]?phrase|сид[- ]?фраз|приватн\w*\s+ключ|private\s+key",
    re.I)

_TOKENS = [
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),                       # OpenAI/DeepSeek-подобные ключи
    re.compile(r"\b(?:ghp|gho|ghs|github_pat)_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}"),   # JWT
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]
# длинная «каша» из букв и цифр: hex/base64-токены
_BLOB = re.compile(r"\b(?=[A-Za-z0-9_\-+/=]*\d)(?=[A-Za-z0-9_\-+/=]*[A-Za-z])[A-Za-z0-9_\-+/=]{24,}")
# 13–19 цифр подряд, можно через пробел/дефис
_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def _cards(text: str) -> list[re.Match[str]]:
    out = []
    for m in _CARD.finditer(text):
        digits = re.sub(r"\D", "", m.group())
        if 13 <= len(digits) <= 19 and _luhn(digits):
            out.append(m)
    return out


def find_secret(text: str) -> str | None:
    """Почему текст нельзя сохранять (коротко, без самого секрета) или None."""
    if _KEYWORDS.search(text):
        return "похоже на пароль, код или платёжные данные"
    if any(p.search(text) for p in _TOKENS) or _BLOB.search(text):
        return "похоже на ключ или токен"
    if _cards(text):
        return "похоже на номер карты"
    return None


def redact(text: str, extra: tuple[str, ...] = ()) -> str:
    """Текст для хранения: известные секреты (extra) и токены/карты -> ***; реплика с ключевыми
    словами секрета — целиком REDACTED_MESSAGE."""
    for s in extra:
        if s and len(s) >= 4:
            text = text.replace(s, "***")
    if _KEYWORDS.search(text):
        return REDACTED_MESSAGE
    for p in _TOKENS:
        text = p.sub("***", text)
    text = _BLOB.sub("***", text)
    for m in reversed(_cards(text)):
        text = text[:m.start()] + "***" + text[m.end():]
    return text
