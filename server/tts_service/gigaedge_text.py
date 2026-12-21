"""Подготовка русской фразы для GigaEdge VITS. Ударная гласная кодируется заглавной."""

from __future__ import annotations

import re
import struct
import zlib
from bisect import bisect_right
from pathlib import Path
from typing import Iterator

import numpy as np

from server.services.text_norm import normalize_for_tts

from .accent import ContextAccent

VOWELS = "аоуыэяёюие"
LETTER_CODES = {ch: i for i, ch in enumerate("-абвгдеёжзийклмнопрстуфхцчшщъыьэюя", 1)}
WORD = re.compile(r"[а-яё\u0301]+")
MAX_PHRASE = 130


def phrases(text: str) -> Iterator[str]:
    """Ограничиваем размер матрицы внимания. Сначала делим по предложениям, затем по словам."""
    # Словарь API ставит + перед ударной гласной, нормализатор читает обычный + как «плюс».
    text = re.sub(r"\+([аоуыэяёюие])", r"\1" + "\u0301", text, flags=re.I)
    text = normalize_for_tts(text).lower().replace("…", ".").replace("—", ",").replace("–", ",")
    text = re.sub(r"[^а-яё\u0301.,;:?! -]+", " ", text)
    for sentence in re.split(r"(?<=[.?!])\s+", text):
        sentence = " ".join(sentence.split())
        while sentence:
            end = len(sentence)
            if end > MAX_PHRASE:
                end = sentence.rfind(" ", 0, MAX_PHRASE + 1)
                if end <= 0:
                    end = MAX_PHRASE
            part, sentence = sentence[:end], sentence[end:].lstrip()
            if re.search(r"[а-яё]", part):
                yield part


class WordDictionary:
    """GEWD v1. Ищем по первому слову блока, распаковываем только найденные 16 слов."""

    def __init__(self, file: Path) -> None:
        data = file.read_bytes()
        magic, version, _, blocks, _, size = struct.unpack_from("<4s5I", data)
        start = 24 + blocks * 4
        if (magic != b"GEWD" or version != 1 or len(data) != start + size + 4
                or zlib.adler32(data[:-4]) != int.from_bytes(data[-4:], "little")):
            raise ValueError(f"Повреждён словарь {file.name}")
        self.offsets = np.frombuffer(data, dtype="<u4", count=blocks, offset=24)
        self.body = memoryview(data)[start:-4]

    def _first(self, index: int) -> bytes:
        start = int(self.offsets[index]) + 2
        return bytes(self.body[start:start + self.body[start - 1]])

    def marks(self, word: str) -> list[int]:
        key = bytes(LETTER_CODES[ch] for ch in word)
        block = bisect_right(range(len(self.offsets)), key, key=self._first) - 1
        if block < 0:
            return []
        pos = int(self.offsets[block])
        end = int(self.offsets[block + 1]) if block + 1 < len(self.offsets) else len(self.body)
        current = b""
        while pos < end:
            shared, suffix = self.body[pos:pos + 2]
            pos += 2
            current = current[:shared] + bytes(self.body[pos:pos + suffix])
            pos += suffix
            marks = []
            while True:
                flag = self.body[pos]
                pos += 1
                marks.append(flag & 127)
                if not flag & 128:
                    break
            if current >= key:
                return marks if current == key else []
        return []


class Stresser(ContextAccent):
    def __init__(self, root: Path, model) -> None:
        super().__init__()
        self.model = model
        self.stress = WordDictionary(root / "stress.dict")
        self.yo = WordDictionary(root / "yo.dict")
        self.overrides = dict(line.split("\t") for line in
                              (root / "stress_overrides.tsv").read_text().splitlines()
                              if line and not line.startswith("#"))
        lines = (root / "stress_vocab.txt").read_text().splitlines()
        self.vocab = {s: i for i, s in enumerate(lines)}
        self.max_letters = int(next(s.split()[1] for s in lines if s.startswith("[positions]"))) - 2

    def _unknown(self, word: str, vowels: list[int]) -> int:
        if len(word) > self.max_letters:
            return vowels[-2]
        ids = np.array([[self.vocab[c] for c in ("[bos]", *word, "[eos]")]], np.int64)
        logits, = self.model.run(None, dict(input_ids=ids, attention_mask=np.ones_like(ids),
                                           token_type_ids=np.zeros_like(ids)))
        scores = logits[0, 1:-1]
        odds = scores[:, 1] - np.logaddexp(scores[:, 0], scores[:, 2])
        return vowels[int(odds[vowels].argmax())]

    def _mark(self, match: re.Match) -> str:
        word = match.group()
        if "\u0301" in word:
            return re.sub(r"([аоуыэяёюие])\u0301", lambda m: m[1].upper(), word).replace("\u0301", "")
        if word in self.overrides:
            return re.sub(r"\+(.)", lambda m: m[1].upper(), self.overrides[word])
        vowels = [i for i, c in enumerate(word) if c in VOWELS]
        if "е" in word and "ё" not in word:
            for i in self.yo.marks(word):
                if word[i] == "е":
                    word = word[:i] + "ё" + word[i + 1:]
        if "ё" in word:
            return word.replace("ё", "Ё")
        if len(vowels) < 2:
            return word
        indices = [i for i in self.stress.marks(word) if i in vowels]
        if not indices:
            indices = [self._unknown(word, vowels)]
        return "".join(ch.upper() if i in indices else ch for i, ch in enumerate(word))

    def _context(self, phrase: str) -> str:
        # Модели нужен контекст всей фразы. Принимаем только расстановку ударений.
        source = phrase.replace("\u0301", "")
        predicted = self.accent.process_all(source)
        marked = re.sub(r"\+([аоуыэяёюие])", r"\1" + "\u0301", predicted)
        if marked.replace("\u0301", "").replace("ё", "е") != source.replace("ё", "е"):
            raise ValueError("RUAccent изменил текст")
        words = iter(WORD.findall(marked))

        def choose(match: re.Match) -> str:
            word = match.group()
            guess = next(words)
            if "\u0301" in word or "ё" in word or word in self.overrides or guess.count("\u0301") > 1:
                return word
            # RUAccent иногда подменяет «небо» на «нёбо». Решение о е/ё
            # оставляем словарю GigaEdge, включая пропущенную моделью ё.
            if "ё" in guess or ("е" in word and self.yo.marks(word)):
                return word
            return guess

        return WORD.sub(choose, phrase)

    def mark(self, phrase: str) -> str:
        if self.accent is not None:
            try:
                phrase = self._context(phrase)
            except Exception as exc:
                self._accent_error(exc)
        return WORD.sub(self._mark, phrase)
