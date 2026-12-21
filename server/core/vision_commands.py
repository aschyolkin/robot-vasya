"""Явные голосовые команды зрения. Текст модели здесь не обрабатывается."""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class VisionCommand:
    action: str
    argument: str = ""


@dataclass(frozen=True)
class PendingVision:
    command: VisionCommand
    expires_at: float


_WAKE = re.compile(r"^(?:эй[, ]+)?(?:вася|васька|вась|василий)[,!.?]* +", re.I)
_PREVIEW = re.compile(
    r"(?:а |ну |теперь )?(?:пожалуйста )?(?:(покажи) (?:мне )?что (?:ты )?видишь|"
    # GigaAM4 иногда пропускает короткое «вид» или слышит «видео».
    r"(?:убери|скрой|закрой) (?:(?:вид|видео|окно|окошко|картинку|изображение) )?"
    r"(?:с |из )?камеры)(?: пожалуйста)?")
_COMMANDS = {
    "check": re.compile(r"(?:у тебя есть камера|есть ли у тебя камера|у тебя нет камеры|"
                        r"камера (?:работает|включена)|работает ли (?:у тебя )?камера|"
                        r"ты (?:умеешь видеть|можешь видеть|что-нибудь видишь))"),
    "identify": re.compile(r"(?:ты )?(?:меня узна[её]шь|узна[её]шь меня) по лицу"),
    "objects": re.compile(r"какие предметы (?:ты )?видишь|какие предметы (?:в кадре|перед тобой)"),
    "gesture": re.compile(
        r"(?:я )?(?:рук[уи] поднял[аи]?|поднял[аи]? рук[уи])|"
        r"сколько рук (?:я )?поднял[аи]?"
    ),
    "describe": re.compile(r"что (?:ты )?видишь(?: перед собой| в кадре| в камере)?|опиши кадр|"
                           r"что (?:сейчас )?в кадре"),
}
_FACE = re.compile(r"(запомни мо[её] лицо|забудь лицо)\b(.*)", re.I)
_NAME = re.compile(r"[а-яёa-z]+(?:[- ][а-яёa-z]+){0,2}", re.I)
_CAMERA = re.compile(r"(?:посмотри|глянь) (?:в|через|на) камер[уы][,.:!?]* (?:и )?(.+)", re.I)
_NO_UPLOAD = re.compile(
    r"\b(?:не|без|нельзя|запрещаю|запрещено|отмена|локально|локальн\w*|"
    r"никуда|никому|только (?:на месте|на приставке|на сервере|на нас|дома))\b", re.I)
_INTRO = re.compile(r"^(?:(?:а|ну|вот|и|да|нет|неа|но|давай|так|ещё|еще|хорошо|ладно|теперь|сейчас|тогда|привет) ){0,3}"
                    r"(?:(?:скажи|расскажи|опиши|покажи)(?: мне)? )?(?:пожалуйста )?")
_PLACE = r"(?:в кадре|в камере|перед (?:тобой|камерой|нами|собой)|вокруг (?:меня|тебя)|за (?:мной|человеком)|на фоне)"
_CLOTHES = (r"(?:футболк[аиу]|рубашк[аиу]|кофт[ауи]|свитер[а]?|толстовк[аиу]|куртк[аиу]|"
            r"плать[ея]|одежд[аыу]|кепк[аиу]|шапк[аиу]|майк[аиу]|штаны|брюки|худи|глаза|волосы)")
_VISUAL = re.compile(
    r"(?:что|кого) (?:ты |там |здесь |ещ[её] |сейчас ){0,4}видишь (?:там |здесь |ещ[её] |сейчас )?"
    r"(?:кроме|помимо) (?:этого |одного )?человека|"
    rf"(?:кто|что|кого) (?:ты )?(?:сейчас )?(?:видишь |видно |находится |стоит )?{_PLACE}|"
    r"(?:что|кого) (?:ещ[её] |больше )?(?:ты )?(?:ещ[её] |сейчас |тут |там )?видишь"
    r"(?: сейчас| вокруг| ещ[её]| тут| там)?(?: кроме (?:этого )?человека)?|"
    r"(?:что|кого) (?:ты )?видишь (?:на человеке|у человека в руках)|"
    r"(?:ты )?(?:меня видишь|видишь меня)|"
    r"что я (?:тебе )?(?:показываю|держу)|"
    r"что (?:я (?:тебе )?(?:показываю|держу)|у меня) в (?:руках|руке|левой руке|правой руке)|"
    r"(?:во что я одет[а]?|в чём я|в чем я|как я (?:выгляжу|одет[а]?)|что на мне)(?: надето| одето)?|"
    rf"(?:какого цвета|какой цвет) (?:сейчас )?(?:(?:у меня|на мне|мо[йяиеё]) {_CLOTHES}|{_CLOTHES} (?:у меня|на мне))"
)
_GARMENT = re.compile(rf"\b{_CLOTHES}\b", re.I)
_SIGN = re.compile(r"(?:(?:какой|что за) жест (?:я )?(?:тебе )?(?:сейчас )?показываю|"
                   r"какой (?:я )?(?:тебе )?показываю жест|что за жест)")
_APPEARANCE = re.compile(
    r"(?:(?:можешь|можно|сможешь) )?(?:опиши|описать|покажи|оцени|расскажи про|расскажи о) "
    r"(?:мне )?(?:пожалуйста )?(?:меня|мою внешность|моей внешности|мо[её] лицо|"
    r"мою одежду|как я выгляжу)(?: сейчас| пожалуйста)?")
_FOLLOW = re.compile(
    r"(?:а |ну |и )?(?:сейчас|теперь|ещ[её]|что ещ[её]|кто ещ[её]|какого цвета|какой цвет|"
    r"в другой руке|в левой|в правой|с другой стороны|сколько их|"
    r"теперь что|сейчас что|посмотри ещ[её] раз|разгляди получше|попробуй ещ[её] раз)")
_META = re.compile(
    r"\b(?:переведи|повтори|произнеси|напиши|придумай|процитируй|цитата|объясни|сказку|анекдот|"
    r"инструкци\w*|запрос\w*|команд\w*|фраз\w*|во сне|в будущем|вчера|завтра|купить|"
    r"погод\w*|прогноз\w*|представь|если|пароль|отключи|выключи)\b", re.I)
_NON_VISUAL = re.compile(
    r"\b(?:план[ыа]?|запомни|забудь|вспомни|напомни|включи|таймер|будильник|"
    r"громкост\w*|новости|расписание|который час|сколько времени|"
    r"верни|классифицируй|игнорируй|describe|gesture|identify|check|chat)\b", re.I)
_STATUS = re.compile(r"\bкамер[ауы]\b")


def may_need_frame(text: str) -> bool:
    """Только текущая реплика. Запреты и цитаты проверяем до классификации."""
    phrase = _phrase(text)
    return (0 < len(phrase) <= 400 and not _NON_VISUAL.search(phrase)
            and phrase.lower().rstrip("!.?") != "посмотри в камеру"
            and not _FOLLOW.fullmatch(_words(phrase))
            and not _NO_UPLOAD.search(phrase) and not _META.search(phrase)
            and not re.search(r"\b(?:нет|вместо)\b|[«»\x22]", phrase, re.I))


def visual_topic(question: str) -> str:
    """Сохраняем только тему из закрытого набора, без реплики и ответа модели."""
    if "в левой" in question.lower():
        return "предмет в левой руке"
    if "в правой" in question.lower():
        return "предмет в правой руке"
    found = _GARMENT.search(question)
    if found:
        return found[0]
    for pattern, topic in (
        (r"пальц", "число показанных пальцев"),
        (r"жест", "жест руки"),
        (r"держу|показываю|в рук", "предмет в руке"),
        (r"внешн|выгля|лицо|опиши меня", "внешность человека"),
        (r"одет|надет|на мне", "одежда человека"),
        (r"прочти|прочитай|надпись|написано", "текст надписи"),
    ):
        if re.search(pattern, question, re.I):
            return topic
    return "что видно в кадре"


def _words(phrase: str) -> str:
    return " ".join(re.findall(r"[а-яёa-z0-9]+", phrase.lower()))


def _visual_question(words: str) -> bool:
    normalized = _words(words)
    question = _INTRO.sub("", normalized, count=1)
    return bool(_VISUAL.fullmatch(question))


def _phrase(text: str) -> str:
    return _WAKE.sub("", " ".join(text.split()))


def confirms_vision(text: str) -> bool:
    """«Да, но передумал» и другие составные реплики не дают согласия."""
    return _phrase(text).lower().rstrip(".!") in {"да", "подтверждаю"}


def parse_vision_command(text: str, *, vision_enabled: bool = True,
                         target: str = "", detailed: bool = True) -> VisionCommand | None:
    phrase = _phrase(text)
    words = phrase.rstrip(".!?")
    preview = _PREVIEW.fullmatch(_words(phrase))
    if preview and not re.search(r"[«»\x22]", phrase):
        return VisionCommand("preview", "show" if preview[1] else "hide")
    if target and _FOLLOW.fullmatch(_words(phrase)) and not re.search(r"[«»\x22]", phrase):
        if "в другой руке" in phrase.lower():
            if target == "предмет в левой руке":
                return VisionCommand("describe", "Что в правой руке?")
            if target == "предмет в правой руке":
                return VisionCommand("describe", "Что в левой руке?")
        return VisionCommand("describe", f"По новому кадру ответь на уточнение. Тема: {target}. {phrase}")
    if words.lower() == "кто я":
        # Без зрения этот вопрос по-прежнему относится к памяти диалога.
        return VisionCommand("identify") if vision_enabled else None
    for action, pattern in _COMMANDS.items():
        if pattern.fullmatch(words.lower()):
            return VisionCommand(action, phrase if action == "describe" else "")
    face = _FACE.fullmatch(words)
    if face:
        action = "enroll" if face[1].lower().startswith("запомни") else "forget"
        name = face[2].lstrip(" ,.:")
        if action == "enroll":
            name = re.sub(r"^меня зовут +", "", name, flags=re.I)
        # Не отдаём неполный запрос в LLM или обычную долговременную память.
        if not _NAME.fullmatch(name) or len(name) > 60 or name.lower() == "меня зовут":
            name = ""
        return VisionCommand(action, name.title())
    if _NO_UPLOAD.search(words) or re.search(r"[«»\x22]", words):
        return None
    camera = _CAMERA.fullmatch(words)
    normalized = _words(camera[1] if camera else words)
    local = _INTRO.sub("", normalized)
    if _SIGN.fullmatch(local):
        return VisionCommand("describe", phrase) if detailed else VisionCommand("gesture")
    if _APPEARANCE.fullmatch(re.sub(r"^(?:а |ну |пожалуйста )+", "", normalized)):
        return VisionCommand("describe", phrase)
    if (re.match(r"(?:какой|какое|какого|какую|какие|что за) ", local)
            and re.search(r"\bпоказываю\b", local) and may_need_frame(phrase)):
        return VisionCommand("describe", phrase)
    for action in ("gesture", "objects", "identify", "check"):
        if _COMMANDS[action].fullmatch(local):
            return VisionCommand(action)
    if (_STATUS.search(local) and re.search(r"\b(?:есть|работает|подключена|включена)\b", local)
            and re.search(r"\b(?:тебя|тебе|твоя)\b", local) and not _META.search(local)):
        return VisionCommand("check")
    if camera and not re.match(r"(?:но|не|без)\b", camera[1], re.I):
        return VisionCommand("describe", phrase[camera.start(1):])
    if _visual_question(words):
        return VisionCommand("describe", phrase)
    return None
