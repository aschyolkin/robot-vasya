"""Исправление типичных ошибок ASR: GigaAM знает только русский, английские названия пишет по слуху
(«FreeBSD» -> «фри сд», «KDE» -> «ке де е»). Словарь регулярных выражений -> правильное написание;
дополняется по мере находок. Работает над текстом после распознавания, звук не трогает."""

from __future__ import annotations

import re

_RULES: tuple[tuple[str, str], ...] = (
    (r"фри[\s-]*(?:б[\s-]*е[\s-]*с[\s-]*д|бэ[\s-]*эс[\s-]*дэ|бе[\s-]*эс[\s-]*де|би[\s-]*эс[\s-]*ди|бсд|сд|б[\s-]*е|бе|бэ)",
     "FreeBSD"),
    (r"(?:ке|ка|кэ)[\s-]*(?:де|дэ)[\s-]*(?:е|э)|кде", "KDE"),
    (r"плазм[а-я]*\s+(?:ке|ка)[\s-]*(?:де|дэ)", "KDE Plasma"),
    (r"дебиан", "Debian"),
    (r"убунт[ауе]?", "Ubuntu"),
    (r"пайтон|пито́?н", "Python"),
    (r"докер", "Docker"),
    (r"гит[\s-]*хаб", "GitHub"),
    (r"линукс", "Linux"),
)
_COMPILED = tuple((re.compile(rf"(?<![а-яёa-z]){p}(?![а-яёa-z])", re.IGNORECASE), r) for p, r in _RULES)


def fix_asr_text(text: str) -> str:
    for rx, repl in _COMPILED:
        text = rx.sub(repl, text)
    return text
