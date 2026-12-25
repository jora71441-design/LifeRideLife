"""Юнит-тесты для проверки подписи Telegram initData, CORS и HTTP API /api/profile."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import importlib
import json
import sys
import time
import types
import unittest
import urllib.parse
from dataclasses import dataclass
from unittest.mock import AsyncMock, patch

import radar_profiles as rp


def _build_signed_init_data(
    bot_token: str,
    user_dict: dict,
    auth_date: int | None = None,
) -> str:
    """Генерирует валидную строку Telegram.WebApp.initData с HMAC-SHA256 подписью."""
    ts = int(time.time()) if auth_date is None else int(auth_date)
    params = {
        "auth_date": str(ts),
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": json.dumps(user_dict, separators=(",", ":"), ensure_ascii=False),
    }
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    sig = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    params["hash"] = sig
    return urllib.parse.urlencode(params)


class TestTelegramInitDataVerification(unittest.TestCase):
    TOKEN = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"

    def test_valid_init_data_passes_and_extracts_user(self):
        init_data = _build_signed_init_data(
            self.TOKEN,
            {"id": 987654, "username": "cyclist_pro", "first_name": "Иван"},
        )
        verified = rp.verify_telegram_init_data(init_data, self.TOKEN)
        self.assertEqual(verified["telegram_id"], 987654)
        self.assertEqual(verified["username"], "cyclist_pro")
        self.assertEqual(verified["first_name"], "Иван")

    def test_tampered_user_id_fails_signature_check(self):
        init_data = _build_signed_init_data(
            self.TOKEN,
            {"id": 987654, "username": "cyclist_pro", "first_name": "Иван"},
        )
        tampered = init_data.replace("987654", "111111")
        with self.assertRaises(ValueError):
            rp.verify_telegram_init_data(tampered, self.TOKEN)

    def test_wrong_bot_token_fails_signature_check(self):
        init_data = _build_signed_init_data(
            self.TOKEN,
            {"id": 987654, "username": "cyclist_pro", "first_name": "Иван"},
        )
        with self.assertRaises(ValueError):
            rp.verify_telegram_init_data(init_data, "999999:WRONG_TOKEN")

    def test_expired_auth_date_rejected(self):
        old_ts = int(time.time()) - 100_000
        init_data = _build_signed_init_data(
            self.TOKEN,
            {"id": 987654, "first_name": "Иван"},
            auth_date=old_ts,
        )
        with self.assertRaises(ValueError):
            rp.verify_telegram_init_data(init_data, self.TOKEN, max_age_seconds=86400)

    def test_missing_hash_or_empty_init_data_rejected(self):
        with self.assertRaises(ValueError):
            rp.verify_telegram_init_data("", self.TOKEN)
        with self.assertRaises(ValueError):
            rp.verify_telegram_init_data("user=%7B%22id%22%3A1%7D&auth_date=1700000000", self.TOKEN)


class TestMiniAppProfileApiEndpoints(unittest.TestCase):
    TOKEN = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"

    @staticmethod
    def _build_stubs():
        @dataclass
        class StubResponse:
            text: str = ""
            status: int = 200
            content_type: str = "text/plain"
            headers: dict | None = None

        class StubWeb:
            Response = StubResponse
            Request = object
            Application = object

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

        class StubAiogramTypes:
            def __getattr__(self, _name):
                return object

        aiohttp_mod = types.ModuleType("aiohttp")
        aiohttp_mod.web = StubWeb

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

    @staticmethod
    def _make_request(headers=None, body=None, method="GET", path="/api/profile"):
        raw_text = json.dumps(body, ensure_ascii=False) if body is not None else ""

        async def _json():
            return body

        async def _text():
            return raw_text

        return types.SimpleNamespace(
            headers=headers or {},
            method=method,
            path=path,
            json=_json,
            text=_text,
        )

    def _assert_cors_headers(self, resp):
        self.assertIsNotNone(resp.headers)
        self.assertEqual(resp.headers["Access-Control-Allow-Origin"], "*")
        self.assertEqual(resp.headers["Access-Control-Allow-Methods"], "GET, POST, OPTIONS")
        self.assertEqual(
            resp.headers["Access-Control-Allow-Headers"],
            "Content-Type, X-Telegram-Init-Data, Authorization",
        )
        self.assertEqual(resp.headers["Access-Control-Max-Age"], "86400")

    def test_cors_preflight_and_get_post_toggle_profile_endpoints(self):
        stubs = self._build_stubs()
        saved_modules = {k: sys.modules.get(k) for k in [*stubs.keys(), "inline_bot"]}
        try:
            sys.modules.update(stubs)
            sys.modules.pop("inline_bot", None)
            ib = importlib.import_module("inline_bot")
            ib.TOKEN = self.TOKEN

            valid_init = _build_signed_init_data(
                self.TOKEN,
                {"id": 777001, "username": "rider777", "first_name": "Дмитрий"},
            )
            cors_headers = {
                "Origin": "https://jora71441-design.github.io",
                "X-Telegram-Init-Data": valid_init,
            }

            # 1. Preflight OPTIONS через handler и через cors_api_middleware -> 204 + CORS
            opt_req = self._make_request(headers=cors_headers, method="OPTIONS", path="/api/profile")
            opt_resp = asyncio.run(ib.api_options_handler(opt_req))
            self.assertEqual(opt_resp.status, 204)
            self._assert_cors_headers(opt_resp)

            mw_opt_resp = asyncio.run(
                ib.cors_api_middleware(opt_req, AsyncMock(side_effect=AssertionError("should not call handler")))
            )
            self.assertEqual(mw_opt_resp.status, 204)
            self._assert_cors_headers(mw_opt_resp)

            # 2. 401 при невалидной подписи -> CORS присутствует
            unauth_resp = asyncio.run(
                ib.api_get_profile(
                    self._make_request(
                        headers={
                            "Origin": "https://jora71441-design.github.io",
                            "X-Telegram-Init-Data": "hash=bad&user=%7B%22id%22%3A1%7D",
                        }
                    )
                )
            )
            self.assertEqual(unauth_resp.status, 401)
            self._assert_cors_headers(unauth_resp)

            # 3. GET /api/profile когда профиля ещё нет -> 200 {exists: false} + CORS
            with (
                patch.object(ib, "is_supabase_configured", return_value=True),
                patch.object(ib, "get_user_profile", return_value=None),
            ):
                empty_resp = asyncio.run(ib.api_get_profile(self._make_request(headers=cors_headers)))
            self.assertEqual(empty_resp.status, 200)
            self._assert_cors_headers(empty_resp)
            empty_data = json.loads(empty_resp.text)
            self.assertIs(empty_data["exists"], False)
            self.assertIsNone(empty_data["profile"])

            # 4. POST /api/profile сохраняет поля формы и игнорирует подмену telegram_id в body
            captured_upsert = {}

            def fake_upsert(payload):
                captured_upsert.update(payload)
                return {**payload, "updated_at": "2026-12-25T14:00:00+00:00"}

            post_body = {
                "telegram_id": 999999999,  # попытка подмены должна игнорироваться
                "height_cm": 180,
                "inseam_cm": 83,
                "surface": "gravel",
                "riding_style": "comfort_endurance",
                "bike_types": ["гравел", "туринг"],
                "tasks": ["bikepacking"],
                "budget_max": 250000,
                "only_carbon": True,
                "only_electronic": False,
            }
            with (
                patch.object(ib, "is_supabase_configured", return_value=True),
                patch.object(ib, "upsert_user_profile", side_effect=fake_upsert),
            ):
                save_resp = asyncio.run(
                    ib.api_save_profile(
                        self._make_request(headers=cors_headers, body=post_body, method="POST")
                    )
                )
            self.assertEqual(save_resp.status, 200)
            self._assert_cors_headers(save_resp)
            save_data = json.loads(save_resp.text)
            self.assertIs(save_data["ok"], True)
            self.assertIs(save_data["exists"], True)
            self.assertEqual(captured_upsert["telegram_id"], 777001)
            self.assertEqual(captured_upsert["username"], "rider777")
            self.assertEqual(captured_upsert["height_cm"], 180)
            self.assertEqual(captured_upsert["inseam_cm"], 83)
            self.assertEqual(captured_upsert["surface"], "gravel")
            self.assertEqual(captured_upsert["riding_style"], "comfort_endurance")
            self.assertEqual(captured_upsert["bike_types"], ["гравел", "туринг"])
            self.assertEqual(captured_upsert["tasks"], ["bikepacking"])
            self.assertEqual(captured_upsert["budget_max"], 250000)
            self.assertIs(captured_upsert["radar_active"], True)
            self.assertIs(captured_upsert["is_blocked"], False)

            # 5. POST /api/profile валидация некорректного роста -> 400 + CORS
            with patch.object(ib, "is_supabase_configured", return_value=True):
                bad_resp = asyncio.run(
                    ib.api_save_profile(
                        self._make_request(headers=cors_headers, body={"height_cm": 110}, method="POST")
                    )
                )
            self.assertEqual(bad_resp.status, 400)
            self._assert_cors_headers(bad_resp)

            # 6. POST /api/profile/toggle переключает radar_active -> 200 + CORS
            with (
                patch.object(ib, "is_supabase_configured", return_value=True),
                patch.object(ib, "get_user_profile", return_value={**captured_upsert, "radar_active": True}),
                patch.object(
                    ib,
                    "set_radar_active",
                    side_effect=lambda tid, active: {**captured_upsert, "radar_active": active},
                ),
            ):
                toggle_resp = asyncio.run(
                    ib.api_toggle_profile(
                        self._make_request(
                            headers=cors_headers, method="POST", path="/api/profile/toggle"
                        )
                    )
                )
            self.assertEqual(toggle_resp.status, 200)
            self._assert_cors_headers(toggle_resp)
            toggle_data = json.loads(toggle_resp.text)
            self.assertIs(toggle_data["radar_active"], False)
            self.assertIs(toggle_data["profile"]["radar_active"], False)

            # 7. Необработанное исключение внутри /api/profile -> 500 + CORS
            async def crashing_handler(_req):
                raise RuntimeError("boom")

            err500_resp = asyncio.run(
                ib.cors_api_middleware(
                    self._make_request(headers=cors_headers, method="GET", path="/api/profile"),
                    crashing_handler,
                )
            )
            self.assertEqual(err500_resp.status, 500)
            self._assert_cors_headers(err500_resp)
        finally:
            for k, old in saved_modules.items():
                if old is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = old


if __name__ == "__main__":
    unittest.main()
