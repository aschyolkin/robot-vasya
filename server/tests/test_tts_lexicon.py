"""Поправки произношения Silero."""

import unittest

from server.services.tts_lexicon import apply_lexicon


class LexiconTest(unittest.TestCase):
    def test_interjection_split(self) -> None:
        self.assertEqual(apply_lexicon("О да, гениальная идея."), "О! Да. Гениальная идея.")
        self.assertEqual(apply_lexicon("О, нет! Опять ты."), "О! Нет! Опять ты.")
        self.assertEqual(apply_lexicon("Ну, о да."), "Ну, О! Да.")

    def test_untouched(self) -> None:
        for s in ("Обязательно да.", "Слово «код» да и только", "Привет, кожаный мешок."):
            with self.subTest(s=s):
                self.assertEqual(apply_lexicon(s), s)


if __name__ == "__main__":
    unittest.main()
