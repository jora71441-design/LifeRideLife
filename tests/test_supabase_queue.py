"""Юнит-тесты очереди отложенных публикаций OpenCycle (supabase_queue.py)."""

from __future__ import annotations

import os
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

import supabase_queue as sq


class TestFindNextFreeSlot(unittest.TestCase):
    def test_empty_queue_morning_picks_1030(self):
        now = datetime(2026, 12, 25, 9, 0, tzinfo=sq.MSK_TZ)
        slot = sq.find_next_free_slot([], now=now)
        self.assertEqual(slot, datetime(2026, 12, 25, 10, 30, tzinfo=sq.MSK_TZ))

    def test_buffer_exact_10_minutes_allowed(self):
        now = datetime(2026, 12, 25, 10, 20, 0, tzinfo=sq.MSK_TZ)
        slot = sq.find_next_free_slot([], now=now)
        self.assertEqual(slot, datetime(2026, 12, 25, 10, 30, tzinfo=sq.MSK_TZ))

    def test_buffer_under_10_minutes_skips_slot(self):
        now = datetime(2026, 12, 25, 10, 20, 1, tzinfo=sq.MSK_TZ)
        slot = sq.find_next_free_slot([], now=now)
        self.assertEqual(slot, datetime(2026, 12, 25, 15, 0, tzinfo=sq.MSK_TZ))

    def test_buffer_under_10_minutes_before_1930_rolls_to_next_day(self):
        now = datetime(2026, 12, 25, 19, 21, 0, tzinfo=sq.MSK_TZ)
        slot = sq.find_next_free_slot([], now=now)
        self.assertEqual(slot, datetime(2026, 12, 26, 10, 30, tzinfo=sq.MSK_TZ))

    def test_occupied_1030_and_1500_picks_1930_today(self):
        now = datetime(2026, 12, 25, 8, 0, tzinfo=sq.MSK_TZ)
        # Смешанные форматы timestamptz (UTC Z и +03:00), как отдаёт Supabase/Postgres
        occupied = [
            "2026-12-25T07:30:00Z",        # 10:30 МСК
            "2026-12-25T15:00:00+03:00",   # 15:00 МСК
        ]
        slot = sq.find_next_free_slot(occupied, now=now)
        self.assertEqual(slot, datetime(2026, 12, 25, 19, 30, tzinfo=sq.MSK_TZ))

    def test_all_today_slots_occupied_rolls_to_tomorrow_1030(self):
        now = datetime(2026, 12, 25, 8, 0, tzinfo=sq.MSK_TZ)
        occupied = [
            "2026-12-25T07:30:00+00:00",   # 10:30 МСК
            "2026-12-25T12:00:00+00:00",   # 15:00 МСК
            "2026-12-25T16:30:00Z",        # 19:30 МСК
        ]
        slot = sq.find_next_free_slot(occupied, now=now)
        self.assertEqual(slot, datetime(2026, 12, 26, 10, 30, tzinfo=sq.MSK_TZ))

    def test_rolls_across_multiple_days_and_year_boundary(self):
        now = datetime(2026, 12, 31, 14, 55, tzinfo=sq.MSK_TZ)  # 15:00 < 10 мин -> пропущен
        occupied = [
            "2026-12-31T19:30:00+03:00",
            "2027-01-01T10:30:00+03:00",
        ]
        slot = sq.find_next_free_slot(occupied, now=now)
        self.assertEqual(slot, datetime(2027, 1, 1, 15, 0, tzinfo=sq.MSK_TZ))

    def test_fills_freed_gap_slot_after_cancellation(self):
        now = datetime(2026, 12, 25, 9, 0, tzinfo=sq.MSK_TZ)
        occupied = [
            "2026-12-25T15:00:00+03:00",
            "2026-12-25T19:30:00+03:00",
        ]
        slot = sq.find_next_free_slot(occupied, now=now)
        self.assertEqual(slot, datetime(2026, 12, 25, 10, 30, tzinfo=sq.MSK_TZ))

    def test_utc_now_input_is_converted_to_msk(self):
        # 11:55 UTC == 14:55 МСК -> слот 15:00 МСК через 5 мин (< 10 мин), выбираем 19:30 МСК
        now_utc = datetime(2026, 12, 25, 11, 55, tzinfo=timezone.utc)
        slot = sq.find_next_free_slot([], now=now_utc)
        self.assertEqual(slot, datetime(2026, 12, 25, 19, 30, tzinfo=sq.MSK_TZ))

    def test_format_msk_slot(self):
        self.assertEqual(sq.format_msk_slot("2026-12-25T16:30:00Z"), "25.12 в 19:30 МСК")


class TestSupabaseQueueClient(unittest.TestCase):
    def test_unconfigured_supabase_graceful(self):
        with patch.dict(os.environ, {"SUPABASE_URL": "", "SUPABASE_KEY": ""}):
            self.assertFalse(sq.is_supabase_configured())
            with self.assertRaises(RuntimeError) as ctx:
                sq.list_pending_posts()
            self.assertIn("SUPABASE_URL", str(ctx.exception))

    def test_enqueue_post_selects_free_slot_and_returns_total(self):
        now = datetime(2026, 12, 25, 12, 0, tzinfo=sq.MSK_TZ)
        existing = [
            {"id": 1, "scheduled_at": "2026-12-25T15:00:00+03:00", "status": "pending"},
        ]

        captured_payload = {}

        def fake_request(method, query_params=None, payload=None, prefer=None, timeout=20):
            if method == "GET":
                return existing
            if method == "POST":
                captured_payload.update(payload)
                return [{"id": 2, **payload}]
            raise AssertionError(f"Unexpected method: {method}")

        with patch.object(sq, "_supabase_request", side_effect=fake_request):
            row, slot_msk, total = sq.enqueue_post(
                admin_chat_id=303365656,
                photo_file_id="AgACAgIAAxkBAAIB",
                caption_html="<b>Giant Propel</b>",
                title="Giant Propel Advanced (2023)",
                now=now,
            )
            self.assertEqual(row["id"], 2)
            self.assertEqual(slot_msk, datetime(2026, 12, 25, 19, 30, tzinfo=sq.MSK_TZ))
            self.assertEqual(total, 2)
            self.assertEqual(captured_payload["photo_file_id"], "AgACAgIAAxkBAAIB")
            self.assertEqual(captured_payload["status"], "pending")
            self.assertEqual(captured_payload["scheduled_at"], "2026-12-25T19:30:00+03:00")

    def test_list_due_pending_posts_uses_utc_z_filter(self):
        now_msk = datetime(2026, 12, 25, 15, 0, 5, tzinfo=sq.MSK_TZ)
        captured_qs = {}

        def fake_request(method, query_params=None, payload=None, prefer=None, timeout=20):
            captured_qs.update(query_params or {})
            return []

        with patch.object(sq, "_supabase_request", side_effect=fake_request):
            sq.list_due_pending_posts(now=now_msk)
            self.assertEqual(captured_qs["status"], "eq.pending")
            self.assertEqual(captured_qs["scheduled_at"], "lte.2026-12-25T12:00:05Z")
            self.assertEqual(captured_qs["order"], "scheduled_at.asc")


if __name__ == "__main__":
    unittest.main()
