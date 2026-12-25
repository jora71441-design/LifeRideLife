"""Юнит-тесты для Личного кабинета, «Вело-радара», формулы матчинга, 403-обработки и /demand."""

from __future__ import annotations

import asyncio
import importlib
import sys
import types
import unittest
from dataclasses import dataclass
from unittest.mock import AsyncMock, patch

import radar_profiles as rp


class TestRadarMatchingFormula(unittest.TestCase):
    def _base_profile(self, **overrides):
        prof = {
            "telegram_id": 1001,
            "height_cm": 178,
            "budget_max": 250_000,
            "bike_types": ["шоссер"],
            "tasks": [],
            "only_carbon": False,
            "only_electronic": False,
            "radar_active": True,
            "is_blocked": False,
        }
        prof.update(overrides)
        return prof

    def _base_post(self, **overrides):
        post = {
            "height_min": 174,
            "height_max": 181,
            "price_rub": 240_000,
            "bike_type": "шоссер",
            "is_carbon": True,
            "is_electronic": False,
        }
        post.update(overrides)
        return post

    def test_height_tolerance_plus_minus_2_cm(self):
        post = self._base_post(height_min=174, height_max=181)
        # Внутри [172, 183] — совпадает
        self.assertTrue(rp.match_post_to_profile(self._base_profile(height_cm=172), post))
        self.assertTrue(rp.match_post_to_profile(self._base_profile(height_cm=178), post))
        self.assertTrue(rp.match_post_to_profile(self._base_profile(height_cm=183), post))
        # За пределами ±2 см — не совпадает
        self.assertFalse(rp.match_post_to_profile(self._base_profile(height_cm=171), post))
        self.assertFalse(rp.match_post_to_profile(self._base_profile(height_cm=184), post))
        # Если у поста рост не задан — пропускаем проверку роста
        post_no_height = self._base_post(height_min=None, height_max=None)
        self.assertTrue(rp.match_post_to_profile(self._base_profile(height_cm=195), post_no_height))

    def test_bikepacking_matches_gravel_and_touring_only(self):
        profile = self._base_profile(bike_types=[], tasks=["байкпакинг"])
        self.assertTrue(rp.match_post_to_profile(profile, self._base_post(bike_type="гравел")))
        self.assertTrue(rp.match_post_to_profile(profile, self._base_post(bike_type="туринг")))
        self.assertFalse(rp.match_post_to_profile(profile, self._base_post(bike_type="шоссер")))
        self.assertFalse(rp.match_post_to_profile(profile, self._base_post(bike_type="аэрошоссер")))

    def test_empty_classes_and_tasks_match_any_bike_type(self):
        profile = self._base_profile(bike_types=[], tasks=[])
        for bt in ("шоссер", "гравел", "туринг", "кроссач", "аэрошоссер"):
            with self.subTest(bike_type=bt):
                self.assertTrue(rp.match_post_to_profile(profile, self._base_post(bike_type=bt)))

    def test_budget_flex_plus_10_percent_and_unlimited(self):
        profile = self._base_profile(budget_max=250_000)
        # Ровно +10% (275 000) — подходит
        self.assertTrue(rp.match_post_to_profile(profile, self._base_post(price_rub=275_000)))
        # На 1 рубль выше +10% — не подходит
        self.assertFalse(rp.match_post_to_profile(profile, self._base_post(price_rub=275_001)))
        # Без ограничений (budget_max=None) — любая цена
        unlimited = self._base_profile(budget_max=None)
        self.assertTrue(rp.match_post_to_profile(unlimited, self._base_post(price_rub=950_000)))

    def test_carbon_and_electronic_flags(self):
        carbon_only = self._base_profile(only_carbon=True)
        self.assertTrue(rp.match_post_to_profile(carbon_only, self._base_post(is_carbon=True)))
        self.assertFalse(rp.match_post_to_profile(carbon_only, self._base_post(is_carbon=False)))

        elec_only = self._base_profile(only_electronic=True)
        self.assertTrue(rp.match_post_to_profile(elec_only, self._base_post(is_electronic=True)))
        self.assertFalse(rp.match_post_to_profile(elec_only, self._base_post(is_electronic=False)))

        both = self._base_profile(only_carbon=True, only_electronic=True)
        self.assertTrue(
            rp.match_post_to_profile(both, self._base_post(is_carbon=True, is_electronic=True))
        )
        self.assertFalse(
            rp.match_post_to_profile(both, self._base_post(is_carbon=True, is_electronic=False))
        )

    def test_inactive_or_blocked_profiles_do_not_match_when_require_active(self):
        post = self._base_post()
        self.assertFalse(rp.match_post_to_profile(self._base_profile(radar_active=False), post))
        self.assertFalse(rp.match_post_to_profile(self._base_profile(is_blocked=True), post))
        # Для мгновенного подбора в каталоге можно передавать require_active=False
        self.assertTrue(
            rp.match_post_to_profile(
                self._base_profile(radar_active=False), post, require_active=False
            )
        )


class TestHeightValidationCatalogAndDemand(unittest.TestCase):
    def test_parse_height_input_validation(self):
        self.assertEqual(rp.parse_height_input("140"), 140)
        self.assertEqual(rp.parse_height_input("178 см"), 178)
        self.assertEqual(rp.parse_height_input("215"), 215)
        self.assertIsNone(rp.parse_height_input("139"))
        self.assertIsNone(rp.parse_height_input("216"))
        self.assertIsNone(rp.parse_height_input("высокий"))

    def test_find_matching_catalog_bikes_in_stock_limit_3(self):
        profile = {
            "height_cm": 178,
            "budget_max": 200_000,
            "bike_types": ["шоссер"],
            "tasks": [],
            "only_carbon": True,
            "only_electronic": False,
        }
        catalog = [
            {
                "id": 101,
                "category": "bikes",
                "title": "Карбоновый шоссейник Giant на рост 175-182 см",
                "rawText": "🔥 В наличии. – фреймсет: карбон; – группа: Shimano 105.",
                "tags": ["#150_250k", "#вналичии", "#170_180cm", "#шоссер", "#карбон"],
                "price": "195 000 ₽",
                "postUrl": "https://t.me/LifeRideLife/101",
            },
            {
                "id": 102,
                "category": "bikes",
                "title": "Карбоновый шоссейник Trek на рост 176-182 см",
                "rawText": "🔥 Под заказ. – фреймсет: карбон;",
                "tags": ["#150_250k", "#подзаказ", "#170_180cm", "#шоссер", "#карбон"],
                "price": "190 000 ₽",
                "postUrl": "https://t.me/LifeRideLife/102",
            },
            {
                "id": 103,
                "category": "bikes",
                "title": "Алюминиевый шоссейник Merida на рост 175-182 см",
                "rawText": "🔥 В наличии. – фреймсет: алюминиевая рама, карбоновая вилка;",
                "tags": ["#0_150k", "#вналичии", "#170_180cm", "#шоссер"],
                "price": "110 000 ₽",
                "postUrl": "https://t.me/LifeRideLife/103",
            },
            {
                "id": 104,
                "category": "bikes",
                "title": "Карбоновый шоссейник Canyon на рост 174-180 см",
                "rawText": "🔥 В наличии. – фреймсет: карбон CF SL;",
                "tags": ["#150_250k", "#вналичии", "#170_180cm", "#шоссер"],
                "price": "215 000 ₽",  # в пределах +10% от 200 000 (<= 220 000)
                "postUrl": "https://t.me/LifeRideLife/104",
            },
            {
                "id": 105,
                "category": "bikes",
                "title": "Карбоновый шоссейник BMC на рост 176-183 см",
                "rawText": "🔥 В наличии. – фреймсет: карбон;",
                "tags": ["#150_250k", "#вналичии", "#170_180cm", "#шоссер"],
                "price": "185 000 ₽",
                "postUrl": "https://t.me/LifeRideLife/105",
            },
            {
                "id": 106,
                "category": "bikes",
                "title": "Карбоновый шоссейник Scott на рост 175-181 см",
                "rawText": "🔥 В наличии. – фреймсет: карбон;",
                "tags": ["#150_250k", "#вналичии", "#170_180cm", "#шоссер"],
                "price": "180 000 ₽",
                "postUrl": "https://t.me/LifeRideLife/106",
            },
        ]
        matched = rp.find_matching_catalog_bikes(profile, catalog, limit=3)
        # Под заказ (102) и алюминий (103) отсеяны; возвращены 3 самых свежих (106, 105, 104)
        self.assertEqual([b["id"] for b in matched], [106, 105, 104])

    def test_build_demand_report_aggregates_active_profiles(self):
        profiles = [
            {
                "telegram_id": 1,
                "height_cm": 178,
                "budget_max": 250_000,
                "bike_types": ["шоссер", "аэрошоссер"],
                "tasks": [],
                "only_carbon": True,
                "only_electronic": True,
                "radar_active": True,
                "is_blocked": False,
            },
            {
                "telegram_id": 2,
                "height_cm": 175,
                "budget_max": None,
                "bike_types": [],
                "tasks": ["байкпакинг"],
                "only_carbon": False,
                "only_electronic": False,
                "radar_active": True,
                "is_blocked": False,
            },
            {
                "telegram_id": 3,
                "height_cm": 182,
                "budget_max": 150_000,
                "bike_types": ["гравел"],
                "tasks": [],
                "only_carbon": False,
                "only_electronic": False,
                "radar_active": False,  # на паузе — не входит в активные
                "is_blocked": False,
            },
        ]
        report = rp.build_demand_report(profiles)
        self.assertIn("Всего активных радаров: <b>2</b>", report)
        self.assertIn("170–180 см: <b>2</b>", report)
        self.assertIn("🎒 Байкпакинг: <b>1</b>", report)
        self.assertIn("до 250 000 ₽: <b>1</b>", report)
        self.assertIn("Без ограничений: <b>1</b>", report)


class TestRadarNotificationAnd403Handling(unittest.TestCase):
    @staticmethod
    def _build_stubs():
        @dataclass
        class StubInlineKeyboardButton:
            text: str
            url: str | None = None
            callback_data: str | None = None

        @dataclass
        class StubInlineKeyboardMarkup:
            inline_keyboard: list

        class StubFilter:
            def __getattr__(self, _name):
                return self

            def __eq__(self, _other):
                return self

            def startswith(self, _prefix):
                return self

        class StubDispatcher:
            def message(self, *args, **kwargs):
                return lambda fn: fn

            def callback_query(self, *args, **kwargs):
                return lambda fn: fn

            def inline_query(self, *args, **kwargs):
                return lambda fn: fn

            def startup(self):
                return lambda fn: fn

            def shutdown(self):
                return lambda fn: fn

        class StubBot:
            def __init__(self, token=None):
                self.token = token
                self.send_photo = AsyncMock()
                self.send_message = AsyncMock()
                self.edit_message_reply_markup = AsyncMock()

        class StubAiogramTypes:
            def __getattr__(self, _name):
                return object

        aiohttp_mod = types.ModuleType("aiohttp")
        aiohttp_mod.web = types.SimpleNamespace()

        aiogram_mod = types.ModuleType("aiogram")
        aiogram_mod.Bot = StubBot
        aiogram_mod.Dispatcher = StubDispatcher
        aiogram_mod.types = StubAiogramTypes()
        aiogram_mod.F = StubFilter()

        aiogram_filters = types.ModuleType("aiogram.filters")
        aiogram_filters.Command = lambda *args, **kwargs: None

        aiogram_types = types.ModuleType("aiogram.types")
        aiogram_types.BufferedInputFile = lambda data, filename="": (data, filename)
        aiogram_types.InputMediaPhoto = object
        aiogram_types.InlineQueryResultPhoto = object
        aiogram_types.InlineQueryResultsButton = object
        aiogram_types.InlineKeyboardMarkup = StubInlineKeyboardMarkup
        aiogram_types.InlineKeyboardButton = StubInlineKeyboardButton
        aiogram_types.KeyboardButton = lambda text="": text
        aiogram_types.ReplyKeyboardMarkup = lambda keyboard=None, resize_keyboard=True: (
            keyboard,
            resize_keyboard,
        )

        aiogram_webhook = types.ModuleType("aiogram.webhook")
        aiogram_webhook_srv = types.ModuleType("aiogram.webhook.aiohttp_server")
        aiogram_webhook_srv.SimpleRequestHandler = object
        aiogram_webhook_srv.setup_application = lambda *args, **kwargs: None

        return {
            "aiohttp": aiohttp_mod,
            "aiogram": aiogram_mod,
            "aiogram.filters": aiogram_filters,
            "aiogram.types": aiogram_types,
            "aiogram.webhook": aiogram_webhook,
            "aiogram.webhook.aiohttp_server": aiogram_webhook_srv,
        }

    def test_notify_matching_radar_users_handles_403_and_sends_buttons(self):
        stubs = self._build_stubs()
        saved = {k: sys.modules.get(k) for k in [*stubs.keys(), "inline_bot"]}
        try:
            sys.modules.update(stubs)
            sys.modules.pop("inline_bot", None)
            ib = importlib.import_module("inline_bot")

            class TelegramForbiddenError(Exception):
                status_code = 403

            profiles = [
                {
                    "telegram_id": 111,
                    "height_cm": 178,
                    "budget_max": 250_000,
                    "bike_types": ["аэрошоссер"],
                    "tasks": [],
                    "only_carbon": True,
                    "only_electronic": True,
                    "radar_active": True,
                    "is_blocked": False,
                },
                {
                    "telegram_id": 222,
                    "height_cm": 176,
                    "budget_max": 260_000,
                    "bike_types": [],
                    "tasks": [],
                    "only_carbon": False,
                    "only_electronic": False,
                    "radar_active": True,
                    "is_blocked": False,
                },
                {
                    "telegram_id": 333,
                    "height_cm": 195,  # не подходит по росту
                    "budget_max": None,
                    "bike_types": [],
                    "tasks": [],
                    "only_carbon": False,
                    "only_electronic": False,
                    "radar_active": True,
                    "is_blocked": False,
                },
            ]

            sent_calls = []

            async def fake_send_message(**kwargs):
                if kwargs["chat_id"] == 222:
                    raise TelegramForbiddenError("Forbidden: bot was blocked by the user")
                sent_calls.append(kwargs)

            ib.bot.send_message = AsyncMock(side_effect=fake_send_message)
            blocked_ids = []
            sleep_calls = []

            async def fake_sleep(delay):
                sleep_calls.append(delay)

            post_meta = {
                "height_min": 174,
                "height_max": 181,
                "price_rub": 270_000,  # <= 250 000 * 1.10 (275 000)
                "bike_type": "аэрошоссер",
                "is_carbon": True,
                "is_electronic": True,
            }

            with (
                patch.object(ib, "is_supabase_configured", return_value=True),
                patch.object(ib, "list_active_radar_profiles", return_value=profiles),
                patch.object(ib, "mark_user_blocked", side_effect=lambda uid: blocked_ids.append(uid) or True),
                patch.object(ib.asyncio, "sleep", side_effect=fake_sleep),
            ):
                stats = asyncio.run(
                    ib.notify_matching_radar_users(
                        post_meta,
                        "Giant Propel Advanced (2023)",
                        "https://t.me/LifeRideLife/610",
                    )
                )

            self.assertEqual(stats, {"matched": 2, "sent": 1, "blocked": 1, "errors": 0})
            self.assertEqual(blocked_ids, [222])
            self.assertEqual(sleep_calls, [0.05])
            self.assertEqual(len(sent_calls), 1)

            msg_kwargs = sent_calls[0]
            self.assertEqual(msg_kwargs["chat_id"], 111)
            self.assertIn("🎯 Нашёл вариант под твои параметры", msg_kwargs["text"])
            self.assertIn("178 см", msg_kwargs["text"])
            self.assertIn("Giant Propel Advanced (2023)", msg_kwargs["text"])
            self.assertIn("https://t.me/LifeRideLife/610", msg_kwargs["text"])

            kb_rows = msg_kwargs["reply_markup"].inline_keyboard
            self.assertEqual(kb_rows[0][0].text, "👀 Открыть пост")
            self.assertEqual(kb_rows[0][0].url, "https://t.me/LifeRideLife/610")
            self.assertEqual(kb_rows[0][1].text, "💬 Написать @Piti4")
            self.assertEqual(kb_rows[0][1].url, "https://t.me/Piti4")
            self.assertEqual(kb_rows[1][0].text, "⏸ Пауза радара")
            self.assertEqual(kb_rows[1][0].callback_data, "rad:pause")

            # Проверяем 4-шаговый сценарий анкеты + мгновенный подбор при сохранении
            ib.bot.send_message = AsyncMock()
            user = types.SimpleNamespace(id=555, username="rider555", first_name="Alex")
            start_msg = types.SimpleNamespace(
                from_user=user,
                chat=types.SimpleNamespace(id=555),
                text="/start radar",
                answer=AsyncMock(),
            )
            with (
                patch.object(ib, "is_supabase_configured", return_value=True),
                patch.object(ib, "get_user_profile", return_value=None),
            ):
                asyncio.run(ib.cmd_ping(start_msg))

            self.assertIn(555, ib._radar_sessions)
            self.assertEqual(ib._radar_sessions[555]["step"], "height")

            height_msg = types.SimpleNamespace(
                from_user=user,
                chat=types.SimpleNamespace(id=555),
                text="179",
                forward_origin=None,
                forward_from=None,
                forward_from_chat=None,
                forward_date=None,
                answer=AsyncMock(),
            )
            asyncio.run(ib.handle_admin_draft_edit(height_msg))
            self.assertEqual(ib._radar_sessions[555]["height_cm"], 179)
            self.assertEqual(ib._radar_sessions[555]["step"], "classes")

            cb_msg = types.SimpleNamespace(
                chat=types.SimpleNamespace(id=555),
                text="",
                edit_text=AsyncMock(),
                edit_reply_markup=AsyncMock(),
            )
            for data in ("rad:tsk:bikepacking", "rad:step3", "rad:bdg:250000", "rad:flg:carbon"):
                cb = types.SimpleNamespace(
                    from_user=user,
                    data=data,
                    message=cb_msg,
                    answer=AsyncMock(),
                )
                asyncio.run(ib.handle_radar_callback(cb))

            saved_payloads = []
            sample_catalog = [
                {
                    "id": 701,
                    "category": "bikes",
                    "title": "Карбоновый гравел Canyon на рост 176-184 см",
                    "rawText": "🔥 В наличии. – фреймсет: карбон CF SL;",
                    "tags": ["#150_250k", "#вналичии", "#170_180cm", "#гравел", "#карбон"],
                    "price": "240 000 ₽",
                    "postUrl": "https://t.me/LifeRideLife/701",
                }
            ]
            save_cb = types.SimpleNamespace(
                from_user=user,
                data="rad:save",
                message=cb_msg,
                answer=AsyncMock(),
            )
            with (
                patch.object(ib, "is_supabase_configured", return_value=True),
                patch.object(
                    ib,
                    "upsert_user_profile",
                    side_effect=lambda p: saved_payloads.append(p) or p,
                ),
                patch.object(ib, "_load_catalog_items_list", return_value=sample_catalog),
            ):
                asyncio.run(ib.handle_radar_callback(save_cb))

            self.assertEqual(len(saved_payloads), 1)
            self.assertEqual(saved_payloads[0]["height_cm"], 179)
            self.assertEqual(saved_payloads[0]["tasks"], ["bikepacking"])
            self.assertEqual(saved_payloads[0]["budget_max"], 250_000)
            self.assertIs(saved_payloads[0]["only_carbon"], True)
            self.assertNotIn(555, ib._radar_sessions)

            # Проверяем отображение inseam_cm и нового текста клубного сертификата в /cabinet
            cab_with_inseam = rp.format_cabinet_text({**saved_payloads[0], "inseam_cm": 82})
            self.assertIn("Инсим: <b>82 см</b>", cab_with_inseam)
            self.assertIn(
                "🔒 Разблокируется при покупке велосипеда — даёт право скидок на кемпы и продукцию Abhaz Band, а также дружеских клубов и магазинов.",
                cab_with_inseam,
            )
            cab_without_inseam = rp.format_cabinet_text(saved_payloads[0])
            self.assertNotIn("Инсим:", cab_without_inseam)

            final_text = cb_msg.edit_text.await_args.args[0]
            self.assertIn("Карбоновый гравел Canyon", final_text)
            self.assertIn("Как только выйдет новый вариант под тебя — пришлю первым", final_text)
        finally:
            for k, old in saved.items():
                if old is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = old


if __name__ == "__main__":
    unittest.main()
