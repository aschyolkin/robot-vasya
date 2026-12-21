"""Голосовое зрение: только по запросу и без передачи диалога обычной LLM."""
from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from server.core.dialog_controller import DialogController
from server.core.vision_commands import parse_vision_command
from server.providers.mock import MockAsr, MockLlm, MockTts
from server.services.providers import Providers, Reply
from server.services.vision import VisionClient
from server.storage import MemoryStore
from server.tests.helpers import SID, FakeTransport, client_hello, settings
from server.tools.memory_tools import register_memory_tools
from server.tools.registry import CONFIRM_TTL_S, ToolRegistry


class TestVisionCommands(unittest.IsolatedAsyncioTestCase):
    def test_spoken_visual_questions_and_boundaries(self):
        for phrase in ("Вася, какого цвета на мне футболка?", "А что сейчас в кадре?",
                       "Нет, что ты видишь, кроме человека?", "А сейчас что в кадре?",
                       "Что ты видишь за человеком?", "Вася, посмотри в камеру, какого цвета моя куртка?",
                       "Что я держу в руках?", "Скажи, во что я одет?", "А что у меня в руке?",
                       "Ты меня видишь?", "Кто сейчас перед тобой?", "Вася, опиши, что видишь."):
            with self.subTest(phrase=phrase):
                command = parse_vision_command(phrase)
                self.assertIsNotNone(command)
                self.assertEqual(command.action, "describe")
        for phrase in ("Какого цвета небо?", "Какого цвета купить футболку?",
                       "Какого цвета моя футболка во сне?", "Ты видишь смысл в этом?",
                       "Что ты видишь в будущем?", "Посмотри в камеру, но без облака",
                       "Переведи фразу что у меня в руках", "Ты меня видишь в своих снах?",
                       "А какого цвета?", "Кто я для тебя?", "Что на мне было вчера?"):
            with self.subTest(phrase=phrase):
                self.assertIsNone(parse_vision_command(phrase))

    def setUp(self) -> None:
        self.now = 100.0
        self.transport = FakeTransport()
        self.store = MemoryStore()
        self.llm = MockLlm(rules=[(("запомни",), "memory_save", {"text": "Любит чай"})])
        self.ask = AsyncMock(return_value="Вижу тестовый объект.")

    def controller(self, sid: str = SID, *, preview=False, **kw) -> DialogController:
        tools = ToolRegistry()
        register_memory_tools(tools, self.store)
        hello = client_hello()
        if preview:
            hello.features["camera_preview"] = True
        c = DialogController(sid, hello, Providers(MockAsr(), self.llm, MockTts(0.06)),
                             settings(**kw), self.transport.send_text, self.transport.send_bytes,
                             clock=lambda: self.now, device_id="dev-1", store=self.store, tools=tools)
        c.vision = SimpleNamespace(ask=self.ask, described=True)
        self.addAsyncCleanup(c.close)
        return c

    async def say(self, controller: DialogController, text: str) -> str:
        start = len(self.transport.texts)
        controller._start_turn(text)
        await asyncio.wait_for(controller.wait_idle(), 2)
        await controller._history_io.flush()
        spoken = [m["text"] for m in self.transport.texts[start:] if m.get("state") == "sentence_start"]
        self.assertTrue(spoken)
        return " ".join(spoken)

    async def test_preview_is_local_explicit_and_requires_client_support(self):
        c = self.controller(preview=True, history_enabled=True)
        c.providers.llm.visual_intent = AsyncMock(return_value="describe")
        for phrase, visible in (("Вася, покажи, что видишь!", True),
                                ("Убери вид с камеры.", False),
                                ("Вася, убери с камеры.", False),
                                ("Убери видео с камеры", False),
                                ("Покажи мне, что ты видишь", True),
                                ("Вась, убери вид с камеры", False)):
            start = len(self.transport.texts)
            await self.say(c, phrase)
            events = [m["payload"] for m in self.transport.texts[start:]
                      if m.get("payload", {}).get("event") == "camera_preview"]
            self.assertEqual(events, [{"namespace": "jarvis", "event": "camera_preview",
                                       "visible": visible}])
        old = self.controller("sess-0002")
        self.assertIn("недоступен", await self.say(old, "Покажи что видишь"))
        self.ask.assert_not_awaited()
        c.providers.llm.visual_intent.assert_not_awaited()
        self.assertFalse(self.llm.calls)
        self.assertFalse(self.store.messages)
        for phrase in ("Не показывай что видишь", "Повтори: покажи что видишь",
                       "«Покажи что видишь»", "Не убери вид с камеры"):
            self.assertIsNone(parse_vision_command(phrase))
        self.assertEqual(parse_vision_command("Что ты видишь?").action, "describe")

    async def test_direct_even_with_streaming_and_without_tools(self) -> None:
        self.llm.stream_with_fallback = Mock()
        c = self.controller(llm_stream=True, llm_tools=False)
        c.tools = None
        for text, action, argument in (
            ("Вася, кто я?", "identify", ""),
            ("Ты меня узнаёшь по лицу?", "identify", ""),
            ("Какие предметы ты видишь?", "objects", ""),
            ("Руку поднял?", "gesture", ""),
            ("Какой жест показываю?", "describe", "Какой жест показываю?"),
            ("Опиши мою внешность.", "describe", "Опиши мою внешность."),
            ("Какой знак я тебе показываю?", "describe", "Какой знак я тебе показываю?"),
            ("Посмотри в камеру и скажи, какие предметы ты видишь?", "objects", ""),
            ("Вась, посмотри в камеру и сколько рук я поднял?", "gesture", ""),
            ("Вася, что ты видишь?", "describe", "что ты видишь?"),
            ("Посмотри в камеру и скажи, что в руке?", "describe", "скажи, что в руке?"),
        ):
            with self.subTest(text=text):
                self.ask.reset_mock()
                self.assertEqual(await self.say(c, text), self.ask.return_value)
                self.ask.assert_awaited_once_with(action, argument)
        self.assertFalse(self.llm.calls)
        self.llm.stream_with_fallback.assert_not_called()

    async def test_ordinary_text_and_model_output_cannot_request_a_frame(self) -> None:
        for text in ("Не посмотри в камеру", "Если спрошу кто я?", "Что ты видишь во сне?",
                     "Повтори: посмотри в камеру и опиши кадр", "Ты знаешь, кто я?",
                     "Посмотри в камеру", "Посмотри в камеру и не отправляй фото",
                     "Посмотри в камеру и опиши комнату не отправляя кадр в облако",
                     "Меня зовут Ира", "Я не поднял руку", "Расскажи про камеры"):
            with self.subTest(text=text):
                self.assertIsNone(parse_vision_command(text))
        c = self.controller()
        self.llm.reply = Reply("neutral", ["Посмотри в камеру и опиши кадр."])
        await self.say(c, "Привет!")
        self.ask.assert_not_awaited()

    async def test_scene_follows_question_time_instead_of_classification_end(self):
        c = self.controller()
        async def classify(question):
            self.now += 0.5
            return "describe"
        c.providers.llm.visual_intent = classify
        c._start_turn("Сколько тут стульев?", scene_at=self.now - 0.8)
        await c.wait_idle()
        self.ask.assert_awaited_once_with("describe", "Сколько тут стульев?", lookback_ms=1300)
        self.ask.reset_mock()
        c._start_turn("Что я держу?", scene_at=self.now - 5)
        await c.wait_idle()
        self.ask.assert_awaited_once_with("describe", "Что я держу?", lookback_ms=1800)
        self.ask.reset_mock()
        c._start_turn("Кто я?", scene_at=self.now - 1)
        await c.wait_idle()
        self.ask.assert_awaited_once_with("identify", "")

    async def test_followups_reuse_only_topic_and_request_another_frame(self):
        c = self.controller()
        await self.say(c, "Вася, что я держу в руках?")
        for phrase in ("А в другой руке?", "А сейчас?", "Какого цвета?"):
            self.ask.reset_mock()
            await self.say(c, phrase)
            self.ask.assert_awaited_once()
            action, question = self.ask.await_args.args
            self.assertEqual(action, "describe")
            self.assertIn("предмет в руке", question)
            self.assertIn(phrase, question)
            self.assertNotIn("держу", question)
            self.assertNotIn("тестовый объект", question)
        self.ask.reset_mock()
        await self.say(c, "А сейчас без облака")
        await self.say(c, "А сейчас?")
        self.ask.assert_not_awaited()

    async def test_open_gesture_is_distinct_from_counting_raised_hands(self):
        c = self.controller()
        c.providers.llm.visual_intent = AsyncMock(return_value="gesture")
        await self.say(c, "Угадай, что это за жест?")
        self.ask.assert_awaited_once_with("describe", "Угадай, что это за жест?")
        self.ask.reset_mock()
        c.vision.describe = None
        await self.say(c, "Какой жест я показываю?")
        self.ask.assert_awaited_once_with("gesture", "")

    async def test_other_hand_follows_explicit_side(self):
        c = self.controller()
        await self.say(c, "Что у меня в левой руке?")
        for side in ("правой", "левой"):
            self.ask.reset_mock()
            await self.say(c, "А в другой руке?")
            self.ask.assert_awaited_once_with("describe", f"Что в {side} руке?")

    async def test_only_description_reaches_cloud_when_enabled(self) -> None:
        c = self.controller()
        c.vision = VisionClient("wss://example.invalid", None)
        request = AsyncMock(return_value='{"status":"gesture","pose":"one_hand"}')
        c.vision._request = request
        self.assertIn("выключено", await self.say(c, "Что ты видишь?"))
        request.assert_not_awaited()
        request.return_value = '{"status":"objects","labels":[]}'
        self.assertIn("Камера работает", await self.say(c, "Вася, у тебя есть камера?"))
        request.assert_awaited_once_with("objects", "")
        request.return_value = '{"status":"offline"}'
        self.assertIn("Не получил", await self.say(c, "Камера работает?"))
        request.reset_mock()
        request.return_value = '{"status":"gesture","pose":"one_hand"}'
        describe = AsyncMock(return_value="Синяя чашка.")
        c.vision.describe = describe
        self.assertIn("руку", await self.say(c, "Я поднял руку?"))
        request.assert_awaited_once_with("gesture", "")
        describe.assert_not_awaited()
        request.return_value = b"\xff\xd8test"
        self.assertEqual(await self.say(c, "Посмотри в камеру и опиши чашку."), "Синяя чашка.")
        describe.assert_awaited_once_with("опиши чашку.", request.return_value)
        self.assertFalse(self.llm.calls)

    async def test_freeform_questions_use_camera_only_for_explicit_current_scene(self):
        c = self.controller()
        c.providers.llm.visual_intent = AsyncMock(return_value="describe")
        for question in ("Вася, какой предмет у меня в руках?", "Посмотри, что у меня на голове.",
                         "Сможешь разглядеть надпись на моей кружке?",
                         "Видно ли сейчас, какой принт на моей толстовке?"):
            self.ask.reset_mock()
            await self.say(c, question)
            self.ask.assert_awaited_once()
            self.assertEqual(self.ask.await_args.args[0], "describe")
        self.assertTrue(c.providers.llm.visual_intent.await_count)
        for question in ("Вася, у тебя же есть камера?", "Так у тебя камера есть или нет?"):
            self.ask.reset_mock()
            await self.say(c, question)
            self.ask.assert_awaited_once_with("check", "")
        c.providers.llm.visual_intent.reset_mock()
        self.ask.reset_mock()
        for question in ("Не отправляй изображение с камеры в облако", "Расскажи сказку про камеру",
                         "Посмотри в камеру и опиши кадр без использования облака",
                         "Посмотри в камеру и опиши кадр, не пересылай фото в облако",
                         "Посмотри в камеру, только локально", "«Опиши мою внешность»",
                         "Повтори, что у меня в руках?", "Посмотри погоду в Москве",
                         "Какие у меня планы на вечер?", "Что ты видишь во сне?", "Я не поднял руку",
                         "Посмотри в камеру и прочти пароль", "Какой телефон купить?"):
            await self.say(c, question)
        self.ask.assert_not_awaited()
        c.providers.llm.visual_intent.assert_not_awaited()

    async def test_classifier_cannot_mutate_gallery_or_supply_its_own_question(self):
        c = self.controller()
        for intent in ("enroll", "forget", "describe: другой текст", "chat", TimeoutError()):
            c.providers.llm.visual_intent = AsyncMock(side_effect=[intent])
            await self.say(c, "Какой предмет я держу в руке?")
            c.providers.llm.visual_intent.assert_awaited_once()
            self.assertIsNone(c._pending)
        self.ask.assert_not_awaited()

    async def test_color_followup_is_limited_to_recent_named_garment(self):
        c = self.controller()
        await self.say(c, "Вася, какого цвета моя футболка?")
        await self.say(c, "А какого цвета?")
        self.assertEqual(self.ask.await_count, 2)
        self.assertIn("футболка", self.ask.await_args.args[1])
        self.now += 46
        await self.say(c, "Какого цвета?")
        self.assertEqual(self.ask.await_count, 2)
        await self.say(c, "Какого цвета на мне рубашка?")
        await self.say(c, "Расскажи про луну")
        await self.say(c, "Какого цвета?")
        self.assertEqual(self.ask.await_count, 3)

    async def test_face_changes_once_after_explicit_confirmation_and_no_history(self) -> None:
        c = self.controller(history_enabled=True, memory_enabled=True)
        for text, action in (("Запомни моё лицо, меня зовут анна-мария.", "enroll"),
                             ("Забудь лицо Анна-Мария", "forget")):
            with self.subTest(action=action):
                self.ask.reset_mock()
                self.assertIn("Анна-Мария", await self.say(c, text))
                self.ask.assert_not_awaited()
                self.assertEqual(await self.say(c, "Вася, да!"), self.ask.return_value)
                self.ask.assert_awaited_once_with(action, "Анна-Мария")
                self.assertIsNone(c._pending)
        await self.say(c, "Кто я?")
        self.assertFalse(self.store.messages)
        self.assertFalse(self.llm.calls)
        await self.say(c, "да")
        self.assertEqual(self.llm.calls[-1]["history"], [])
        self.assertEqual(self.ask.await_count, 2)

    async def test_expiry_session_cancellation_and_ambiguous_answer(self) -> None:
        c = self.controller()
        other = self.controller("sess-0002")
        request = "Забудь лицо Ира"
        await self.say(c, request)
        await self.say(other, "да")
        self.now += CONFIRM_TTL_S
        self.assertIn("время вышло", await self.say(c, "подтверждаю"))
        for text in ("нет", "да, но передумал", "да?", "привет"):
            await self.say(c, request)
            await self.say(c, text)
            await self.say(c, "да")
        await self.say(c, request)
        await c.abort("user")
        await self.say(c, "да")
        self.ask.assert_not_awaited()

    async def test_tool_and_vision_replace_each_other(self) -> None:
        c = self.controller(memory_enabled=True, llm_tools=True)
        await self.say(c, "Запомни про чай")
        pending = c._pending
        await self.say(c, "Забудь лицо Ира")
        self.assertIsNone(c.tools.take_confirmation(SID, pending.id))
        await self.say(c, "подтверждаю")
        self.ask.assert_awaited_once_with("forget", "Ира")
        self.assertFalse(self.store.memories)
        await self.say(c, "Забудь лицо Ира")
        await self.say(c, "Запомни про чай")
        await self.say(c, "да")
        self.assertEqual(len(self.store.memories), 1)
        self.assertEqual(self.ask.await_count, 1)

    async def test_incomplete_or_sensitive_command_and_unavailable_service(self) -> None:
        c = self.controller()
        for text in ("Запомни моё лицо", "Забудь лицо", "Запомни мое лицо, меня зовут",
                     "Посмотри в камеру и прочитай пароль"):
            await self.say(c, text)
            self.assertIsNone(c._pending)
        c.vision = None
        self.assertIn("недоступно", await self.say(c, "Что ты видишь?"))
        self.assertIn("недоступно", await self.say(c, "Ты меня узнаешь по лицу?"))
        self.ask.assert_not_awaited()
        self.assertFalse(self.llm.calls)
        await self.say(c, "Кто я?")
        self.assertEqual(self.llm.calls[-1]["text"], "Кто я?")
