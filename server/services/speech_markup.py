"""Лёгкая разметка интонации в ответах LLM (сарказм голосом), без SSML от модели.

LLM пишет в предложениях:
    [пауза]          пауза ~300 мс
    {+текст}         выше и медленнее (издёвка, ключевое слово)
    {-текст}         ниже и медленнее (ворчливо, «добивка»)
    {>текст}         быстро (скороговорка)
Сервер разбирает это в сегменты (текст + относительная высота/темп) — TTS-сервис сам собирает SSML из
белого списка значений, текст экранирует. Неизвестная/битая разметка не ломает речь: скобки и
маркеры просто выбрасываются. Субтитры — plain_text() без разметки.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

PAUSE_MS = 300
MAX_SEGMENTS = 40

# маркер -> (сдвиг высоты в ступенях относительно базового голоса, темп)
STYLES = {"+": (2, "slow"), "-": (-1, "slow"), ">": (0, "fast")}

_TOKEN = re.compile(r"\[\s*(?:пауза|pause)\s*\]|\{([+\->])\s*([^{}\[\]]*?)\s*\}", re.I)


@dataclass(frozen=True)
class Segment:
    text: str = ""
    pitch_step: int = 0          # ступени относительно базовой высоты голоса
    rate: str | None = None      # slow | fast | None
    break_ms: int = 0            # >0 — пауза вместо текста


def _clean(text: str) -> str:
    """Остатки разметки (непарные скобки, маркеры) — убрать."""
    text = re.sub(r"\[\s*(?:пауза|pause)\b|\{\s*[+\->]?|[}\[\]]", "", text, flags=re.I)
    return re.sub(r"\s{2,}", " ", text)


def parse(sentence: str) -> list[Segment]:
    out: list[Segment] = []
    pos = 0
    for m in _TOKEN.finditer(sentence):
        before = _clean(sentence[pos:m.start()])
        if before.strip():
            out.append(Segment(before))
        if m.group(1) is None:
            out.append(Segment(break_ms=PAUSE_MS))
        else:
            step, rate = STYLES[m.group(1)]
            inner = _clean(m.group(2))
            if inner.strip():
                out.append(Segment(inner, step, rate))
        pos = m.end()
    tail = _clean(sentence[pos:])
    if tail.strip():
        out.append(Segment(tail))
    # паузы по краям не нужны; лимит сегментов — остаток склеиваем простым текстом
    while out and out[0].break_ms:
        out.pop(0)
    while out and out[-1].break_ms:
        out.pop()
    if len(out) > MAX_SEGMENTS:
        rest = " ".join(s.text for s in out[MAX_SEGMENTS - 1:] if s.text)
        out = out[:MAX_SEGMENTS - 1] + [Segment(rest)]
    return out


_SENTENCE_END = re.compile(r"(?<=[.!?…])\s+")
QUESTION_STEP = 1      # вопрос — на ступень выше базового голоса
MAX_STEP = 3


def mark_questions(segments: list[Segment], step: int = QUESTION_STEP) -> list[Segment]:
    """Вопросительные предложения — на ступень выше.

    Базовый голос Васи — Silero pitch="low": в нём подъём тона на вопросе сжат (замер 2026-11-10: +18 %
    против +30 % у обычного голоса) и на слух пропадает. Предложение, которое кончается на «?»,
    поднимаем целиком на `step`; остальные не трогаем. Сегменты режутся по границам предложений.
    """
    if not step or not any("?" in s.text for s in segments):
        return segments
    parts: list[Segment] = []
    for seg in segments:
        if seg.break_ms:
            parts.append(seg)
            continue
        for piece in _SENTENCE_END.split(seg.text):
            if piece.strip():
                parts.append(Segment(piece, seg.pitch_step, seg.rate))
    out: list[Segment] = []
    start = 0                                    # начало текущего предложения в out
    for seg in parts:
        out.append(seg)
        end = seg.text.rstrip()[-1:] if seg.text else ""
        if end and end in ".!?…":
            if end == "?":
                for i in range(start, len(out)):
                    s = out[i]
                    if s.text:
                        out[i] = Segment(s.text, min(MAX_STEP, s.pitch_step + step), s.rate)
            start = len(out)
    return out[:MAX_SEGMENTS] if len(out) <= MAX_SEGMENTS else segments


def plain_text(sentence: str) -> str:
    """Текст для субтитров и истории: без разметки (текст без разметки не меняется)."""
    if not re.search(r"[{}\[\]]", sentence):
        return sentence.strip()
    text = " ".join(s.text.strip() for s in parse(sentence) if s.text.strip())
    return re.sub(r"\s+([,.!?…:;])", r"\1", text).strip()
