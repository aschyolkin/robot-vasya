"""Локальная расстановка ударений перед передачей текста в синтезатор."""
from __future__ import annotations

import logging
import os
from pathlib import Path
import re
from threading import Lock

log = logging.getLogger(__name__)
_load_lock = Lock()
_WORD = re.compile(r"[а-яё+]+", re.I)


def _accent_options():
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    return options


class ContextAccent:
    def __init__(self) -> None:
        self.accent = None
        self.accent_errors = 0
        self.overrides: dict[str, str] = {}

    def load_ruaccent(self, root: Path) -> None:
        """Загружаем один раз до прогрева синтезатора, без скачивания при запросах."""
        try:
            os.environ["HF_HUB_OFFLINE"] = "1"
            if not (root / "nn/nn_omograph/turbo3.1/model.onnx").is_file():
                raise FileNotFoundError("RUAccent turbo3.1")
            from ruaccent import RUAccent, session_helper

            accent = RUAccent()
            # RUAccent 1.6.0 не принимает SessionOptions. Ограничиваем только
            # его четыре сессии при старте, не меняя настройки ONNX для VITS.
            with _load_lock:
                original = session_helper.SessionOptions
                try:
                    session_helper.SessionOptions = _accent_options
                    accent.load(workdir=str(root), omograph_model_size="turbo3.1",
                                use_dictionary=False, device="CPU")
                finally:
                    session_helper.SessionOptions = original
            self.accent = accent
            # RUAccent 1.6.0 сдвигает ударение в «к двери» и «у двери».
            self.overrides.setdefault("двери", "дв+ери")
        except Exception as exc:
            self._accent_error(exc)

    def _accent_error(self, exc: Exception) -> None:
        self.accent_errors += 1
        if self.accent_errors == 1:
            log.warning("Используем встроенные ударения вместо RUAccent (%s)", type(exc).__name__)


class SileroAccent(ContextAccent):
    """Silero принимает '+' перед гласной. Размечаем текст до экранирования SSML."""

    def mark(self, text: str) -> str:
        text = re.sub(r"([аоуыэяёюие])\u0301", r"+\1", text, flags=re.I)
        if self.accent is None or not text:
            return text
        try:
            source = text.replace("+", "").lower()
            result = self.accent.process_all(source)
            if result.replace("+", "").replace("ё", "е") != source.replace("ё", "е"):
                raise ValueError("RUAccent изменил текст")
            words = iter(_WORD.findall(result))

            def choose(match: re.Match) -> str:
                word = match.group()
                guess = next(words)
                if "+" in word or "ё" in word.lower() or "ё" in guess:
                    return word
                guess = self.overrides.get(word.lower(), guess)
                if guess.count("+") != 1 or not re.search(r"\+[аоуыэяёюие]", guess):
                    return word
                index = guess.index("+")
                return word[:index] + "+" + word[index:]

            return _WORD.sub(choose, text)
        except Exception as exc:
            self._accent_error(exc)
            return text
