"""Нормализация текста для TTS: цифр и латиницы в результате быть не должно."""

import re
import unittest

from server.services.text_norm import normalize_for_tts as norm


class TextNormTest(unittest.TestCase):
    def check(self, src: str, expected: str) -> None:
        self.assertEqual(norm(src), expected)

    def test_time_and_dates(self) -> None:
        self.check("Сейчас 14:35", "Сейчас четырнадцать тридцать пять")
        self.check("В 7:05", "В семь ноль пять")
        self.check("в 9:00", "в девять ноль ноль")
        self.check("10 ноября 2026 года", "десятое ноября две тысячи двадцать шестого года")
        self.check("10.11.2026", "десятое ноября две тысячи двадцать шестого года")
        self.check("в 2026 году", "в две тысячи двадцать шестом году")
        self.check("25:99", "двадцать пять:девяносто девять")   # не время — просто числа

    def test_units_agreement(self) -> None:
        self.check("83%", "восемьдесят три процента")
        self.check("11%", "одиннадцать процентов")
        self.check("21%", "двадцать один процент")
        self.check("18 ГБ", "восемнадцать гигабайт")
        self.check("-7°C", "минус семь градусов")
        self.check("4 мс", "четыре миллисекунды")
        self.check("1 мин", "одна минута")
        self.check("4,5 ГГц", "четыре целых пять десятых гигагерца")

    def test_numbers_with_words(self) -> None:
        self.check("1 копейка, 2 минуты, 21 устройство", "одна копейка, две минуты, двадцать одно устройство")
        self.check("1 254 рубля", "тысяча двести пятьдесят четыре рубля")
        self.check("за 37 000.", "за тридцать семь тысяч.")
        self.check("минус 7 градусов", "минус семь градусов")

    def test_latin(self) -> None:
        self.check("YouTube и Home Assistant", "ютуб и хоум ассистант")
        self.check("USB-микрофон", "ю эс би-микрофон")
        self.check("TrueNAS", "тру нас")
        self.check("WebSocket", "веб сокет")
        self.check("XYZ", "экс уай зед")

    def test_no_digits_or_latin_left(self) -> None:
        samples = ["Сервер TrueNAS загружен на 12%, ОЗУ свободно 18 ГБ.", "Пинг 4 мс, CPU 37°",
                   "Версия 2.47.2, порт 30766", "Курс $1,5 и €3", "Jellyfin, qBittorrent, Prowlarr",
                   "№5 & 6+7", "Wi-Fi 2,4 ГГц"]
        for s in samples:
            with self.subTest(s=s):
                self.assertIsNone(re.search(r"[0-9A-Za-z]", norm(s)), norm(s))

    def test_empty_and_plain(self) -> None:
        self.assertEqual(norm(""), "")
        self.assertEqual(norm("Привет, кожаный мешок."), "Привет, кожаный мешок.")


if __name__ == "__main__":
    unittest.main()
