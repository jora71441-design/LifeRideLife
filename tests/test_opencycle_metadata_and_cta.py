"""Юнит-тесты для спойлера хэштегов, CTA-кнопки в канале и метаданных матчинга OpenCycle."""

from __future__ import annotations

import asyncio
import importlib
import sys
import types
import unittest
from dataclasses import dataclass
from datetime import datetime
from unittest.mock import AsyncMock, patch

import opencycle_pipeline as oc
import supabase_queue as sq


class TestHashtagSpoilerAndEscaping(unittest.TestCase):
    def _sample_data(self, **overrides):
        base = {
            "brand": "Giant",
            "model": "Propel Advanced",
            "year": "2023",
            "generation": "",
            "bike_type_title": "Карбоновый аэрошоссейник",
            "bike_type": "аэрошоссер",
            "bike_classes": ["#аэрошоссер"],
            "frame_size": "M",
            "ett_cm": "55",
            "manufacturer_height_min": 171,
            "manufacturer_height_max": 181,
            "weight_kg": "7.9",
            "condition_label": "отличное",
            "stars_frame": 5,
            "stars_drivetrain": 5,
            "stars_wheels": 5,
            "supplier_price_rub": 220000,
            "availability": "в наличии",
            "spec_frameset": "карбон Advanced-Grade Composite с аэропрофилем и скрытой проводкой",
            "spec_groupset": "Shimano 105 Di2 2x12",
            "spec_wheels": "Giant SLR 2 50 мм карбон",
            "info_summary": "Быстрый аэрошоссейник для скорости < 45 км/ч & ровного темпа на равнинах.",
            "is_electronic": True,
            "is_carbon": True,
        }
        base.update(overrides)
        return base

    def test_format_post_caption_wraps_hashtags_in_spoiler_after_escape(self):
        caption = oc.format_post_caption(self._sample_data(), "Giant Propel 2023 в наличии 220 000 р")
        self.assertIn("<tg-spoiler>", caption)
        self.assertTrue(caption.endswith("</tg-spoiler>"))
        # HTML-спецсимволы экранированы до оборачивания, а теги ссылки и спойлера целые
        self.assertIn("&lt; 45 км/ч &amp; ровного темпа", caption)
        self.assertIn('<a href="https://t.me/liferidelife_ai">Помощник</a>', caption)
        # Хэштеги находятся строго внутри <tg-spoiler>...</tg-spoiler>
        spoiler_part = caption.split("<tg-spoiler>", 1)[1].rsplit("</tg-spoiler>", 1)[0]
        self.assertIn("#150_250к", spoiler_part)
        self.assertIn("#вналичии", spoiler_part)
        self.assertIn("#170_180cm", spoiler_part)
        self.assertIn("#аэрошоссер", spoiler_part)
        self.assertIn("#электро", spoiler_part)
        self.assertIn("#liferidelife @LifeRideLife", spoiler_part)
        self.assertLessEqual(oc.rendered_caption_length(caption), oc.MAX_CAPTION_LENGTH)

    def test_prepare_edited_caption_html_escapes_before_spoiler_and_handles_multiline_tags(self):
        edited_plain = (
            "Карбоновый гравийник Basso на рост 174–181 см\n\n"
            "💰 Цена: 245 000 р.\n"
            "ℹ️ Универсал для гравия & асфальта < 9 кг.\n"
            "📲 Помощник // Кемпы Abhaz Band\n\n"
            "#150_250к #вналичии #170_180cm #гравел\n"
            "#basso #shimano #liferidelife @LifeRideLife"
        )
        html_caption = oc.prepare_edited_caption_html(edited_plain)
        self.assertIn("гравия &amp; асфальта &lt; 9 кг.", html_caption)
        self.assertIn(oc.FOOTER_LINKS_HTML, html_caption)
        self.assertEqual(html_caption.count("<tg-spoiler>"), 1)
        self.assertIn(
            "<tg-spoiler>#150_250к #вналичии #170_180cm #гравел\n"
            "#basso #shimano #liferidelife @LifeRideLife</tg-spoiler>",
            html_caption,
        )
        # Повторный вызов не дублирует <tg-spoiler>
        self.assertEqual(oc.wrap_hashtag_footer_spoiler(html_caption), html_caption)

    def test_update_caption_price_preserves_spoiler_wrapper(self):
        caption = oc.format_post_caption(self._sample_data(), "в наличии 220 000 р")
        updated = oc.update_caption_price(caption, 280000)
        self.assertIn("💰 Цена: 280 000 р.", updated)
        self.assertEqual(updated.count("<tg-spoiler>"), 1)
        self.assertTrue(updated.endswith("</tg-spoiler>"))
        spoiler_part = updated.split("<tg-spoiler>", 1)[1].rsplit("</tg-spoiler>", 1)[0]
        self.assertIn("#250_400к", spoiler_part)
        self.assertNotIn("#150_250к", spoiler_part)


class TestBikeMetadataExtractionAndSync(unittest.TestCase):
    def test_distinguishes_touring_from_gravel_for_bikepacking(self):
        touring_data = {
            "brand": "Surly",
            "model": "Disc Trucker",
            "year": "2022",
            "bike_type_title": "Хромолевый туринг для байкпакинга",
            "bike_type": "туринг",
            "bike_classes": ["#гравел"],
            "manufacturer_height_min": 175,
            "manufacturer_height_max": 185,
            "supplier_price_rub": 150000,
            "spec_frameset": "хромолевая рама Cr-Mo 4130 с бонками под багажники",
            "spec_groupset": "Shimano Sora 3x9",
            "is_electronic": False,
            "is_carbon": False,
        }
        meta = oc.extract_bike_metadata(touring_data, "Surly Disc Trucker туринг 150 000 р")
        self.assertEqual(meta["bike_type"], "туринг")
        self.assertEqual(meta["height_min"], 178)  # 175 + 3 см
        self.assertEqual(meta["height_max"], 185)
        self.assertEqual(meta["price_rub"], 165000)  # 150 000 + 15 000
        self.assertFalse(meta["is_electronic"])
        self.assertFalse(meta["is_carbon"])

        caption = oc.format_post_caption(touring_data, "Surly Disc Trucker туринг 150 000 р")
        self.assertIn("#туринг", caption)

        gravel_data = {
            "brand": "Canyon",
            "model": "Grail CF SL 8",
            "year": "2023",
            "bike_type_title": "Карбоновый гравийник",
            "bike_type": "гравел",
            "bike_classes": ["#гравел"],
            "manufacturer_height_min": 178,
            "manufacturer_height_max": 184,
            "supplier_price_rub": 260000,
            "spec_frameset": "карбон Canyon Grail CF SL",
            "spec_groupset": "Shimano GRX 810 2x11",
            "is_electronic": False,
            "is_carbon": True,
        }
        g_meta = oc.extract_bike_metadata(gravel_data, "Canyon Grail CF SL 8 260 000 р")
        self.assertEqual(g_meta["bike_type"], "гравел")
        self.assertEqual(g_meta["height_min"], 181)  # 178 + 3 см
        self.assertEqual(g_meta["height_max"], 184)
        self.assertEqual(g_meta["price_rub"], 275000)
        self.assertFalse(g_meta["is_electronic"])
        self.assertTrue(g_meta["is_carbon"])

    def test_electronic_drivetrain_variants(self):
        for groupset in (
            "Shimano Ultegra Di2 R8170",
            "SRAM Force eTap AXS 2x12",
            "Campagnolo Super Record EPS",
            "WheelTop EDS TX беспроводная",
            "L-TWOO eRX 2x12 электроника",
        ):
            with self.subTest(groupset=groupset):
                self.assertTrue(oc.detect_is_electronic(groupset_text=groupset))

        for mech in ("Shimano 105 R7000 2x11", "Shimano GRX 600", "SRAM Rival 1 механика"):
            with self.subTest(groupset=mech):
                self.assertFalse(oc.detect_is_electronic(groupset_text=mech))

    def test_carbon_frame_does_not_misclassify_alloy_frame_with_carbon_fork(self):
        self.assertFalse(
            oc.detect_is_carbon(
                spec_frameset="алюминиевая рама ALUXX SL, карбоновая вилка",
                bike_type_title="Алюминиевый шоссейник",
                llm_is_carbon=True,
            )
        )
        self.assertFalse(
            oc.detect_is_carbon(
                spec_frameset="alloy 6061 frame with carbon fork",
                bike_type_title="Гравийник",
            )
        )
        self.assertTrue(
            oc.detect_is_carbon(
                spec_frameset="карбоновый фреймсет OCLV 500 со скрытой проводкой",
                bike_type_title="Карбоновый шоссейник",
            )
        )

    def test_sync_metadata_from_caption_after_manual_edits(self):
        initial_meta = {
            "height_min": 174,
            "height_max": 181,
            "price_rub": 235000,
            "bike_type": "шоссер",
            "is_electronic": False,
            "is_carbon": True,
        }
        edited_caption = oc.prepare_edited_caption_html(
            "Алюминиевый туринг Surly на рост 176–186 см\n\n"
            "🔥 В наличии. Доставка по всей РФ.\n"
            "🧍 На рост: 176–186± см;\n"
            "💰 Цена: 199 000 р.\n"
            "⚙️ Комплектация:\n"
            "– фреймсет: алюминиевая рама, карбоновая вилка;\n"
            "– группа: L-TWOO eRX 2x12;\n"
            "– колёса: DT Swiss.\n\n"
            "#150_250к #вналичии #170_180cm #туринг #surly #электро #liferidelife @LifeRideLife"
        )
        synced = oc.sync_metadata_from_caption(initial_meta, edited_caption)
        self.assertEqual(synced["price_rub"], 199000)
        self.assertEqual(synced["height_min"], 176)
        self.assertEqual(synced["height_max"], 186)
        self.assertEqual(synced["bike_type"], "туринг")
        self.assertTrue(synced["is_electronic"])
        self.assertFalse(synced["is_carbon"])


class TestSupabaseEnqueueMetadataPayload(unittest.TestCase):
    def test_enqueue_post_sends_matching_metadata_fields(self):
        now = datetime(2026, 12, 25, 9, 0, tzinfo=sq.MSK_TZ)
        captured_payload = {}

        def fake_request(method, query_params=None, payload=None, prefer=None, timeout=20):
            if method == "GET":
                return []
            if method == "POST":
                captured_payload.update(payload)
                return [{"id": 7, **payload}]
            raise AssertionError(f"Unexpected method: {method}")

        metadata = {
            "height_min": 174,
            "height_max": 181,
            "price_rub": 235000,
            "bike_type": "аэрошоссер",
            "is_electronic": True,
            "is_carbon": True,
        }
        with patch.object(sq, "_supabase_request", side_effect=fake_request):
            row, _, total = sq.enqueue_post(
                admin_chat_id=303365656,
                photo_file_id="file_123",
                caption_html="<tg-spoiler>#аэрошоссер</tg-spoiler>",
                title="Giant Propel Advanced (2023)",
                now=now,
                metadata=metadata,
            )

        self.assertEqual(row["id"], 7)
        self.assertEqual(total, 1)
        self.assertEqual(captured_payload["height_min"], 174)
        self.assertEqual(captured_payload["height_max"], 181)
        self.assertEqual(captured_payload["price_rub"], 235000)
        self.assertEqual(captured_payload["bike_type"], "аэрошоссер")
        self.assertIs(captured_payload["is_electronic"], True)
        self.assertIs(captured_payload["is_carbon"], True)


class TestChannelPostCTAKeyboard(unittest.TestCase):
    @staticmethod
    def _import_inline_bot_with_stubs():
        """Импортирует inline_bot с лёгкими заглушками aiogram/aiohttp (если пакеты не установлены локально)."""
        @dataclass
        class StubInlineKeyboardButton:
            text: str
            url: str | None = None
            callback_data: str | None = None
            web_app: object | None = None

        @dataclass
        class StubInlineKeyboardMarkup:
            inline_keyboard: list

        class StubFilter:
            def __getattr__(self, _name):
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

        aiohttp_mod = types.ModuleType("aiohttp")
        aiohttp_mod.web = types.SimpleNamespace()

        class StubAiogramTypes:
            Message = object
            CallbackQuery = object
            InlineQuery = object
            Document = object

            def __getattr__(self, _name):
                return object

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

        stubs = {
            "aiohttp": aiohttp_mod,
            "aiogram": aiogram_mod,
            "aiogram.filters": aiogram_filters,
            "aiogram.types": aiogram_types,
            "aiogram.webhook": aiogram_webhook,
            "aiogram.webhook.aiohttp_server": aiogram_webhook_srv,
        }
        return stubs

    def test_channel_cta_keyboard_uses_url_button_and_attached_on_both_publish_paths(self):
        stubs = self._import_inline_bot_with_stubs()
        saved_modules = {k: sys.modules.get(k) for k in [*stubs.keys(), "inline_bot"]}
        try:
            sys.modules.update(stubs)
            sys.modules.pop("inline_bot", None)
            ib = importlib.import_module("inline_bot")

            kb = ib.build_channel_post_keyboard()
            self.assertEqual(len(kb.inline_keyboard), 1)
            self.assertEqual(len(kb.inline_keyboard[0]), 1)
            btn = kb.inline_keyboard[0][0]
            self.assertEqual(btn.text, "🚲 Подобрать вариант под себя")
            self.assertEqual(btn.url, "https://t.me/liferidelife_bot/app?startapp=filter")
            self.assertIsNone(btn.web_app)
            self.assertIsNone(btn.callback_data)

            # Проверяем отправку reply_markup при публикации из очереди (_publish_scheduled_post)
            ib.bot.send_photo = AsyncMock(return_value=types.SimpleNamespace(message_id=777))
            ib.bot.send_message = AsyncMock()
            post_row = {
                "id": 42,
                "status": "pending",
                "admin_chat_id": 303365656,
                "photo_file_id": "file_xyz",
                "caption_html": "Тест <tg-spoiler>#шоссер</tg-spoiler>",
                "title": "Giant TCR (2023)",
            }
            with (
                patch.object(ib, "get_post_by_id", return_value=post_row),
                patch.object(ib, "mark_post_published"),
                patch.object(ib, "trigger_catalog_update_workflow", return_value=(True, "ok")),
            ):
                ok, _ = asyncio.run(ib._publish_scheduled_post(post_row))

            self.assertTrue(ok)
            sched_kwargs = ib.bot.send_photo.await_args.kwargs
            self.assertEqual(sched_kwargs["parse_mode"], "HTML")
            self.assertEqual(
                sched_kwargs["reply_markup"].inline_keyboard[0][0].url,
                "https://t.me/liferidelife_bot/app?startapp=filter",
            )

            # Проверяем отправку reply_markup при мгновенной публикации («✅ В канал сейчас»)
            ib.bot.send_photo = AsyncMock(return_value=types.SimpleNamespace(message_id=778))
            ib.bot.send_message = AsyncMock()
            ib.bot.edit_message_reply_markup = AsyncMock()
            ib._drafts["abcd"] = {
                "draft_id": "abcd",
                "chat_id": 303365656,
                "photo_bytes": b"fakejpg",
                "photo_filename": "bike.jpg",
                "caption": "Тест <tg-spoiler>#гравел</tg-spoiler>",
                "preview_message_id": 10,
                "status": "ready",
            }
            callback = types.SimpleNamespace(
                from_user=types.SimpleNamespace(id=ib.ADMIN_ID),
                data="oc:pub:abcd",
                answer=AsyncMock(),
            )
            with patch.object(ib, "trigger_catalog_update_workflow", return_value=(True, "ok")):
                asyncio.run(ib.handle_opencycle_callback(callback))

            pub_kwargs = ib.bot.send_photo.await_args.kwargs
            self.assertEqual(pub_kwargs["parse_mode"], "HTML")
            self.assertEqual(
                pub_kwargs["reply_markup"].inline_keyboard[0][0].text,
                "🚲 Подобрать вариант под себя",
            )
            self.assertEqual(
                pub_kwargs["reply_markup"].inline_keyboard[0][0].url,
                "https://t.me/liferidelife_bot/app?startapp=filter",
            )

            # Проверяем: правка цены + постановка в очередь передаёт обновлённые метаданные в enqueue_post
            ib.bot.edit_message_caption = AsyncMock()
            ib.bot.send_message = AsyncMock()
            ib._drafts["ef01"] = {
                "draft_id": "ef01",
                "chat_id": 303365656,
                "source_text": "Canyon Grail CF SL 8 250 000 р",
                "photo_bytes": b"fakejpg",
                "photo_file_id": "file_queue_1",
                "photo_filename": "bike.jpg",
                "caption": (
                    "Карбоновый гравийник Canyon на рост 181–186 см\n\n"
                    "🧍 На рост: 181–186± см;\n"
                    "💰 Цена: 265 000 р.\n\n"
                    "<tg-spoiler>#250_400к #вналичии #180_190cm #гравел #canyon #shimano #liferidelife @LifeRideLife</tg-spoiler>"
                ),
                "parsed_data": {"brand": "Canyon", "model": "Grail CF SL 8", "year": "2023"},
                "metadata": {
                    "height_min": 181,
                    "height_max": 186,
                    "price_rub": 265000,
                    "bike_type": "гравел",
                    "is_electronic": False,
                    "is_carbon": True,
                },
                "preview_message_id": 11,
                "status": "ready",
            }
            ib._admin_editing_draft_id[ib.ADMIN_ID] = "ef01"
            edit_msg = types.SimpleNamespace(
                from_user=types.SimpleNamespace(id=ib.ADMIN_ID),
                chat=types.SimpleNamespace(id=303365656),
                text="245 000",
                forward_origin=None,
                forward_from=None,
                forward_from_chat=None,
                forward_date=None,
                answer=AsyncMock(),
            )
            asyncio.run(ib.handle_admin_draft_edit(edit_msg))
            self.assertEqual(ib._drafts["ef01"]["metadata"]["price_rub"], 245000)

            enqueued_kwargs = {}

            def fake_enqueue(*args, **kwargs):
                enqueued_kwargs.update(kwargs)
                return (
                    {"id": 99},
                    datetime(2026, 12, 25, 19, 30, tzinfo=sq.MSK_TZ),
                    1,
                )

            queue_cb = types.SimpleNamespace(
                from_user=types.SimpleNamespace(id=ib.ADMIN_ID),
                data="oc:queue:ef01",
                answer=AsyncMock(),
            )
            with (
                patch.object(ib, "is_supabase_configured", return_value=True),
                patch.object(ib, "enqueue_post", side_effect=fake_enqueue),
            ):
                asyncio.run(ib.handle_opencycle_callback(queue_cb))

            self.assertEqual(enqueued_kwargs["metadata"]["price_rub"], 245000)
            self.assertEqual(enqueued_kwargs["metadata"]["height_min"], 181)
            self.assertEqual(enqueued_kwargs["metadata"]["height_max"], 186)
            self.assertEqual(enqueued_kwargs["metadata"]["bike_type"], "гравел")
            self.assertIs(enqueued_kwargs["metadata"]["is_carbon"], True)
            self.assertIs(enqueued_kwargs["metadata"]["is_electronic"], False)
        finally:
            for k, old in saved_modules.items():
                if old is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = old


if __name__ == "__main__":
    unittest.main()
