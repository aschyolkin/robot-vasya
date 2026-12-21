"""Поправки произношения для Silero (после text_norm.normalize_for_tts, перед синтезом).

Каждая поправка найдена на слух (server/bench/fix_lab.py) — добавлять по мере того, как огрехи замечены:
* «О да, гениальная…» Silero сливает в «Ада генияльная»; «О! Да. Гениальная…» звучит верно
  (проверено 2026-11-10, eugene-low, вариант 3).
WORDS — словарь «слово -> написание для Silero» (`+` перед ударной гласной), пока пуст: в контексте
поправки выше «гениальная» читается правильно.
"""

from __future__ import annotations

import re

WORDS: dict[str, str] = {}

# «О да», «О, нет!» -> «О! Да.» / «О! Нет!» — междометие отдельно, «да/нет» отдельным предложением
_INTERJECTION = re.compile(r"(?<!\w)([Оо])\s*[,!]?\s+(да|нет|Да|Нет)(?!\w)\s*([,.!?…]*)\s*")


def _interjection(m: re.Match) -> str:
    punct = m.group(3)
    end = punct[-1] if punct and punct[-1] in ".!?…" else "."
    return f"О! {m.group(2).capitalize()}{end} "


def _capitalize_after_stop(text: str) -> str:
    return re.sub(r"([.!?…]\s+)([а-яё])", lambda m: m.group(1) + m.group(2).upper(), text)


def apply_lexicon(text: str) -> str:
    out = _INTERJECTION.sub(_interjection, text)
    for word, spelled in WORDS.items():
        out = re.sub(rf"(?<!\w){re.escape(word)}(?!\w)", spelled, out, flags=re.I)
    return _capitalize_after_stop(out).strip()
