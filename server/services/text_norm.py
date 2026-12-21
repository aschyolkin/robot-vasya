"""Нормализация текста перед TTS (ТЗ server/03): цифры, латиница и сокращения -> русские слова.

Silero v5_6_ru молча пропускает цифры и латиницу. Ответы приходят от LLM (DeepSeek просим писать числа
словами) и из результатов инструментов (время, проценты, названия) — нормализатор их страхует.

Правила (порядок важен): время 14:35, даты 10.11.2026 / «10 ноября» / «2026 года», числа с единицами
(83%, 18 ГБ, -7°) с согласованием формы, разряды «1 254», дроби, остальные числа; латиница — словарь
известных названий, аббревиатуры по буквам (USB -> ю-эс-би), прочее — транслитерация.
Падежей в общем виде не угадываем: число без подсказки читается в именительном.
"""

from __future__ import annotations

import re

from num2words import num2words

MONTHS_GEN = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября",
              "октября", "ноября", "декабря")

# слова женского рода после числа: «1 копейка» -> «одна», «2 минуты» -> «две»
FEMININE = re.compile(r"(копе[йе]к|минут|секунд|миллисекунд|тысяч|недел|штук|серий|сери[яи]|"
                      r"строк|кнопк|ламп|комнат|песн|задач|ошибк|попытк)", re.I)
NEUTER = re.compile(r"(окн|устройств|сообщени|уведомлени|яблок|очк)", re.I)

# единица: (1, 2–4, 5+) — формы после числа
UNITS = {
    "%": ("процент", "процента", "процентов"),
    "°C": ("градус", "градуса", "градусов"), "°": ("градус", "градуса", "градусов"),
    "ГБ": ("гигабайт", "гигабайта", "гигабайт"), "МБ": ("мегабайт", "мегабайта", "мегабайт"),
    "КБ": ("килобайт", "килобайта", "килобайт"), "ТБ": ("терабайт", "терабайта", "терабайт"),
    "ГГц": ("гигагерц", "гигагерца", "гигагерц"), "МГц": ("мегагерц", "мегагерца", "мегагерц"),
    "кГц": ("килогерц", "килогерца", "килогерц"), "Гц": ("герц", "герца", "герц"),
    "мс": ("миллисекунда", "миллисекунды", "миллисекунд"),
    "км": ("километр", "километра", "километров"), "м": ("метр", "метра", "метров"),
    "см": ("сантиметр", "сантиметра", "сантиметров"), "мм": ("миллиметр", "миллиметра", "миллиметров"),
    "кг": ("килограмм", "килограмма", "килограммов"), "г": ("грамм", "грамма", "граммов"),
    "ч": ("час", "часа", "часов"), "мин": ("минута", "минуты", "минут"),
    "сек": ("секунда", "секунды", "секунд"), "руб": ("рубль", "рубля", "рублей"),
    "₽": ("рубль", "рубля", "рублей"), "$": ("доллар", "доллара", "долларов"),
    "€": ("евро", "евро", "евро"), "Вт": ("ватт", "ватта", "ватт"), "кВт": ("киловатт", "киловатта", "киловатт"),
    "В": ("вольт", "вольта", "вольт"), "мм рт. ст.": ("миллиметр ртутного столба",
                                                       "миллиметра ртутного столба",
                                                       "миллиметров ртутного столба"),
}
FEMININE_UNITS = {"мс", "мин", "сек"}

# известные латинские названия (нижний регистр) -> как произносить
LATIN_WORDS = {
    "youtube": "ютуб", "telegram": "телеграм", "home": "хоум", "assistant": "ассистант",
    "jellyfin": "джеллифин", "truenas": "тру нас", "websocket": "веб сокет", "opus": "опус",
    "deepseek": "дипсик", "google": "гугл", "yandex": "яндекс", "alice": "элис", "wi-fi": "вайфай",
    "wifi": "вайфай", "bluetooth": "блютус", "linux": "линукс", "windows": "виндоус", "android": "андроид",
    "iphone": "айфон", "apple": "эпл", "docker": "докер", "python": "пайтон", "n8n": "эн восемь эн",
    "ok": "окей", "okay": "окей", "online": "онлайн", "offline": "офлайн", "email": "имейл",
    "e-mail": "имейл", "netflix": "нетфликс", "spotify": "спотифай", "steam": "стим", "server": "сервер",
    "router": "роутер", "smart": "смарт", "tv": "ти ви", "jarvis": "джарвис", "bender": "бендер",
    "xiaozhi": "сяо чжи", "silero": "силеро", "piper": "пайпер", "whatsapp": "вотсап", "vk": "вэ ка",
    "qbittorrent": "кьюбиторрент", "immich": "иммич", "grafana": "графана", "seerr": "сирр",
    "github": "гитхаб", "chatgpt": "чат джи пи ти", "openai": "опен эй ай", "mcp": "эм си пи",
    "api": "эй пи ай", "usb": "ю эс би", "hdmi": "эйч ди эм ай", "ip": "ай пи", "cpu": "си пи ю",
    "gpu": "джи пи ю", "ram": "рам", "ssd": "эс эс ди", "hdd": "эйч ди ди", "nas": "нас", "pc": "пи си",
    "dns": "ди эн эс", "vpn": "ви пи эн", "url": "ю ар эл", "ai": "эй ай", "led": "лед", "lan": "лан",
}
LETTERS = {"a": "эй", "b": "би", "c": "си", "d": "ди", "e": "и", "f": "эф", "g": "джи", "h": "эйч",
           "i": "ай", "j": "джей", "k": "кей", "l": "эл", "m": "эм", "n": "эн", "o": "оу", "p": "пи",
           "q": "кью", "r": "ар", "s": "эс", "t": "ти", "u": "ю", "v": "ви", "w": "дабл ю", "x": "экс",
           "y": "уай", "z": "зед"}
# русские аббревиатуры, которые Silero читает словом
RU_ABBR = {"ОЗУ": "о зэ у", "ПК": "пэ ка", "ТВ": "тэ вэ", "ЖКХ": "жэ ка ха", "МГУ": "эм гэ у",
           "ГБ": "гигабайт", "МБ": "мегабайт", "ИИ": "и и", "США": "сэ шэ а", "РФ": "эр эф"}

# транслитерация «как прочитал бы русский»: сначала сочетания, потом буквы
_TRANSLIT_MULTI = [("tion", "шн"), ("sch", "ш"), ("sh", "ш"), ("ch", "ч"), ("th", "т"), ("ph", "ф"),
                   ("ck", "к"), ("qu", "кв"), ("oo", "у"), ("ee", "и"), ("ea", "и"), ("ou", "ау"),
                   ("ow", "оу"), ("ay", "ей"), ("ey", "ей"), ("oy", "ой"), ("kh", "х"), ("zh", "ж"),
                   ("ts", "ц"), ("ya", "я"), ("yu", "ю"), ("yo", "ё"), ("ye", "е")]
_TRANSLIT = {"a": "а", "b": "б", "c": "к", "d": "д", "e": "е", "f": "ф", "g": "г", "h": "х", "i": "и",
             "j": "дж", "k": "к", "l": "л", "m": "м", "n": "н", "o": "о", "p": "п", "q": "к", "r": "р",
             "s": "с", "t": "т", "u": "у", "v": "в", "w": "в", "x": "кс", "y": "и", "z": "з"}


def plural_form(n: int, forms: tuple[str, str, str]) -> str:
    n = abs(n)
    if n % 10 == 1 and n % 100 != 11:
        return forms[0]
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return forms[1]
    return forms[2]


def cardinal(n: int, gender: str = "m", case: str = "nominative") -> str:
    words = num2words(n, lang="ru", gender=gender, case=case)
    # «одна тысяча двести» -> «тысяча двести» (так говорят)
    return re.sub(r"^одна тысяча", "тысяча", words) if case == "nominative" else words


def ordinal(n: int, gender: str = "m", case: str = "nominative") -> str:
    return num2words(n, lang="ru", to="ordinal", gender=gender, case=case)


def _gender_of(word: str) -> str:
    if FEMININE.match(word):
        return "f"
    if NEUTER.match(word):
        return "n"
    return "m"


def _decimal(int_part: str, frac: str) -> str:
    return f"{cardinal(int(int_part))} и {' '.join(cardinal(int(d)) for d in frac)}" if len(frac) > 2 \
        else f"{cardinal(int(int_part), 'f')} {plural_form(int(int_part), ('целая', 'целых', 'целых'))} " \
             f"{cardinal(int(frac), 'f')} " + \
             plural_form(int(frac), ("десятая", "десятых", "десятых") if len(frac) == 1
                         else ("сотая", "сотых", "сотых"))


def _time(m: re.Match) -> str:
    h, mi = int(m.group(1)), int(m.group(2))
    if h > 23 or mi > 59:
        return m.group(0)
    minutes = "ноль ноль" if mi == 0 else (f"ноль {cardinal(mi, 'f')}" if mi < 10 else cardinal(mi, "f"))
    return f"{cardinal(h)} {minutes}"


def _numeric_date(m: re.Match) -> str:
    d, mo, y = int(m.group(1)), int(m.group(2)), m.group(3)
    if not (1 <= d <= 31 and 1 <= mo <= 12):
        return m.group(0)
    out = f"{ordinal(d, 'n')} {MONTHS_GEN[mo - 1]}"
    if y:
        year = int(y) if len(y) == 4 else 2000 + int(y)
        out += f" {ordinal(year, case='genitive')} года"
    return out


_YEAR_CASE = {"год": ("nominative", "год"), "года": ("genitive", "года"), "году": ("prepositional", "году"),
              "годом": ("instrumental", "годом")}


def _unit_re() -> str:
    keys = sorted(UNITS, key=len, reverse=True)
    return "|".join(re.escape(k) for k in keys)


_NUM = r"\d{1,3}(?:[  ]\d{3})+|\d+"     # «1 254» с обычным или неразрывным пробелом


def _to_int(s: str) -> int:
    return int(re.sub(r"[  ]", "", s))


def _number_unit(m: re.Match) -> str:
    sign, num, frac, unit = m.group(1) or "", m.group(2), m.group(3), m.group(4)
    prefix = "минус " if sign in ("-", "−") else ("плюс " if sign == "+" else "")
    forms = UNITS[unit]
    if frac:
        return f"{prefix}{_decimal(num, frac)} {forms[1]}"
    n = _to_int(num)
    gender = "f" if unit in FEMININE_UNITS else "m"
    return f"{prefix}{cardinal(n, gender)} {plural_form(n, forms)}"


def _number_word(m: re.Match) -> str:
    sign, num, word = m.group(1) or "", m.group(2), m.group(3)
    prefix = "минус " if sign in ("-", "−") else ""
    return f"{prefix}{cardinal(_to_int(num), _gender_of(word))} {word}"


def _latin(m: re.Match) -> str:
    word = m.group(0)
    low = word.lower()
    if low in LATIN_WORDS:
        return LATIN_WORDS[low]
    # CamelCase (WebSocket, TrueNAS) — по частям
    parts = re.findall(r"[A-Z]+(?=[A-Z][a-z]|\b|\d)|[A-Z]?[a-z]+|[A-Z]+", word)
    if len(parts) > 1:
        return " ".join(_latin_part(p) for p in parts)
    return _latin_part(word)


def _latin_part(word: str) -> str:
    low = word.lower()
    if low in LATIN_WORDS:
        return LATIN_WORDS[low]
    if word.isupper() and len(word) <= 5 or not re.search(r"[aeiouy]", low):
        return " ".join(LETTERS[c] for c in low if c in LETTERS)
    out, i = [], 0
    while i < len(low):
        for src, dst in _TRANSLIT_MULTI:
            if low.startswith(src, i):
                out.append(dst)
                i += len(src)
                break
        else:
            out.append(_TRANSLIT.get(low[i], ""))
            i += 1
    res = "".join(out)
    return re.sub(r"е$", "", res) if low.endswith("e") and len(low) > 3 else res   # немая e: «smile»


def normalize_for_tts(text: str) -> str:
    """Текст для синтеза: без цифр и латиницы. Пустая строка -> пустая строка."""
    if not text:
        return ""
    t = text.replace(" ", " ")
    # даты и время
    t = re.sub(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4}|\d{2})\b", _numeric_date, t)
    t = re.sub(r"\b(\d{1,2}):(\d{2})\b", _time, t)
    months = "|".join(MONTHS_GEN)
    t = re.sub(rf"\b(\d{{1,2}})\s+({months})\b",
               lambda m: f"{ordinal(int(m.group(1)), 'n')} {m.group(2)}", t)
    t = re.sub(r"\b(\d{3,4})\s+(год|года|году|годом)\b",
               lambda m: f"{ordinal(int(m.group(1)), case=_YEAR_CASE[m.group(2)][0])} {m.group(2)}", t)
    # числа с единицами: 83%, 18 ГБ, -7°C, 4,5 ГГц
    t = re.sub(rf"(?<![\w.])([-−+])?({_NUM})(?:[.,](\d+))?\s?({_unit_re()})(?![\w])", _number_unit, t)
    # число + русское слово: согласование рода (1 копейка, 2 минуты)
    t = re.sub(rf"(?<![\w.])([-−])?({_NUM})\s+([а-яё]+)", _number_word, t)
    # дроби и остальные числа
    t = re.sub(r"(?<![\w.])(\d+)[.,](\d+)(?![\w.])", lambda m: _decimal(m.group(1), m.group(2)), t)
    t = re.sub(r"(?<![\w])(-|−)(\d+)", lambda m: f"минус {cardinal(int(m.group(2)))}", t)
    t = re.sub(rf"{_NUM}", lambda m: cardinal(_to_int(m.group(0))), t)
    # латиница и русские аббревиатуры
    t = re.sub(r"[A-Za-z]+(?:-[A-Za-z]+)?", _latin, t)
    t = re.sub(r"\b(" + "|".join(RU_ABBR) + r")\b", lambda m: RU_ABBR[m.group(1)], t)
    t = re.sub(r"\s*№\s*", " номер ", t)
    t = t.replace("&", " и ").replace("+", " плюс ")
    return re.sub(r"[ \t]{2,}", " ", t).strip()
