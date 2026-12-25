"""Клиент очереди отложенных публикаций OpenCycle через Supabase REST API.

Использует только стандартную библиотеку Python (urllib.request) без тяжёлых зависимостей.
Таблица: lrl_scheduled_posts.
Слоты публикации (МСК, UTC+3): 10:30, 15:00, 19:30 (до 3 постов в день, буфер >= 10 мин).
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

MSK_TZ = timezone(timedelta(hours=3))
DAILY_SLOTS_MSK: tuple[tuple[int, int], ...] = (
    (10, 30),
    (15, 0),
    (19, 30),
)
MIN_LEAD_MINUTES = 10
MAX_SLOT_SEARCH_DAYS = 365
TABLE_NAME = "lrl_scheduled_posts"


def get_supabase_config() -> tuple[str, str]:
    """Возвращает (SUPABASE_URL, SUPABASE_KEY) из переменных окружения."""
    url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    key = os.getenv("SUPABASE_KEY", "").strip()
    return url, key


def is_supabase_configured() -> bool:
    """Проверяет, заданы ли обе переменные SUPABASE_URL и SUPABASE_KEY."""
    url, key = get_supabase_config()
    return bool(url and key)


def parse_timestamptz_to_msk(raw_ts: str | datetime) -> datetime:
    """Преобразует ISO-строку timestamptz (UTC/Z/offset) или datetime в МСК (UTC+3)."""
    if isinstance(raw_ts, datetime):
        dt = raw_ts
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(MSK_TZ)

    text = str(raw_ts or "").strip()
    if not text:
        raise ValueError("Пустое значение scheduled_at")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(MSK_TZ)


def format_msk_slot(dt_or_str: datetime | str) -> str:
    """Форматирует дату/время слота в строку вида '25.12 в 19:30 МСК'."""
    dt_msk = parse_timestamptz_to_msk(dt_or_str)
    return f"{dt_msk.strftime('%d.%m')} в {dt_msk.strftime('%H:%M')} МСК"


def _slot_key(dt_msk: datetime) -> tuple[int, int, int, int, int]:
    return (dt_msk.year, dt_msk.month, dt_msk.day, dt_msk.hour, dt_msk.minute)


def find_next_free_slot(
    existing_scheduled_ats: Iterable[str | datetime],
    now: datetime | None = None,
    min_lead_minutes: int = MIN_LEAD_MINUTES,
    slots: tuple[tuple[int, int], ...] = DAILY_SLOTS_MSK,
) -> datetime:
    """Находит ближайший свободный слот публикации (10:30, 15:00, 19:30 МСК).

    Учитывает:
    - буфер минимум min_lead_minutes (по умолчанию 10 минут) от текущего времени МСК;
    - уже занятые слоты из списка pending-постов;
    - автоматический переход на следующие дни, если сегодня все слоты заняты или прошли.
    """
    if now is None:
        now_msk = datetime.now(MSK_TZ)
    elif now.tzinfo is None:
        now_msk = now.replace(tzinfo=MSK_TZ)
    else:
        now_msk = now.astimezone(MSK_TZ)

    earliest_allowed = now_msk + timedelta(minutes=min_lead_minutes)

    occupied: set[tuple[int, int, int, int, int]] = set()
    for raw in existing_scheduled_ats:
        if not raw:
            continue
        try:
            occupied.add(_slot_key(parse_timestamptz_to_msk(raw)))
        except Exception:
            continue

    start_date = now_msk.date()
    for day_offset in range(MAX_SLOT_SEARCH_DAYS):
        day = start_date + timedelta(days=day_offset)
        for hour, minute in slots:
            candidate = datetime(day.year, day.month, day.day, hour, minute, tzinfo=MSK_TZ)
            if candidate < earliest_allowed:
                continue
            if _slot_key(candidate) in occupied:
                continue
            return candidate

    raise RuntimeError("Не удалось найти свободный слот публикации в пределах года.")


# --- HTTP/REST-клиент Supabase ---


def _supabase_request(
    method: str,
    query_params: dict[str, str] | None = None,
    payload: Any = None,
    prefer: str | None = None,
    timeout: int = 20,
) -> Any:
    base_url, api_key = get_supabase_config()
    if not base_url or not api_key:
        raise RuntimeError(
            "Supabase не настроен: задайте переменные окружения SUPABASE_URL и SUPABASE_KEY."
        )

    url = f"{base_url}/rest/v1/{TABLE_NAME}"
    if query_params:
        qs = urllib.parse.urlencode(query_params, safe=":.,()*")
        url = f"{url}?{qs}"

    headers = {
        "apikey": api_key,
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
        "User-Agent": "LifeRideLife-Helper/1.0",
    }
    data_bytes: bytes | None = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if prefer:
        headers["Prefer"] = prefer

    req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="ignore").strip()
            if not raw:
                return None
            return json.loads(raw)
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore").strip()
        raise RuntimeError(f"Supabase HTTP {e.code}: {err_body[:300]}") from e
    except Exception as e:
        raise RuntimeError(f"Ошибка сети Supabase: {e}") from e


def list_pending_posts() -> list[dict[str, Any]]:
    """Возвращает все pending-посты из очереди, отсортированные по scheduled_at по возрастанию."""
    rows = _supabase_request(
        "GET",
        query_params={
            "select": "*",
            "status": "eq.pending",
            "order": "scheduled_at.asc",
        },
    )
    return list(rows) if isinstance(rows, list) else []


def list_due_pending_posts(now: datetime | None = None) -> list[dict[str, Any]]:
    """Возвращает pending-посты, время публикации которых уже наступило (scheduled_at <= now)."""
    if now is None:
        now_utc = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        now_utc = now.replace(tzinfo=timezone.utc)
    else:
        now_utc = now.astimezone(timezone.utc)

    now_utc_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = _supabase_request(
        "GET",
        query_params={
            "select": "*",
            "status": "eq.pending",
            "scheduled_at": f"lte.{now_utc_iso}",
            "order": "scheduled_at.asc",
        },
    )
    return list(rows) if isinstance(rows, list) else []


def get_post_by_id(post_id: int | str) -> dict[str, Any] | None:
    """Загружает одну запись очереди по id."""
    rows = _supabase_request(
        "GET",
        query_params={
            "select": "*",
            "id": f"eq.{post_id}",
            "limit": "1",
        },
    )
    if isinstance(rows, list) and rows:
        return rows[0]
    return None


def enqueue_post(
    admin_chat_id: int,
    photo_file_id: str,
    caption_html: str,
    title: str,
    now: datetime | None = None,
    metadata: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], datetime, int]:
    """Добавляет утверждённый пост в ближайший свободный слот и возвращает (row, slot_msk, total_pending)."""
    pending = list_pending_posts()
    slot_msk = find_next_free_slot(
        [row.get("scheduled_at") for row in pending if row.get("scheduled_at")],
        now=now,
    )

    payload: dict[str, Any] = {
        "admin_chat_id": int(admin_chat_id),
        "photo_file_id": str(photo_file_id),
        "caption_html": caption_html,
        "title": (title or "Велосипед Life Ride Life").strip()[:200],
        "scheduled_at": slot_msk.isoformat(),
        "status": "pending",
    }

    if metadata:
        if metadata.get("height_min") is not None:
            payload["height_min"] = int(metadata["height_min"])
        if metadata.get("height_max") is not None:
            payload["height_max"] = int(metadata["height_max"])
        if metadata.get("price_rub") is not None:
            payload["price_rub"] = int(metadata["price_rub"])
        if metadata.get("bike_type"):
            payload["bike_type"] = str(metadata["bike_type"]).strip()
        if metadata.get("is_electronic") is not None:
            payload["is_electronic"] = bool(metadata["is_electronic"])
        if metadata.get("is_carbon") is not None:
            payload["is_carbon"] = bool(metadata["is_carbon"])

    created = _supabase_request(
        "POST",
        payload=payload,
        prefer="return=representation",
    )
    created_row = created[0] if isinstance(created, list) and created else payload
    return created_row, slot_msk, len(pending) + 1


def mark_post_published(
    post_id: int | str,
    published_message_id: int,
) -> dict[str, Any] | None:
    """Помечает запись в очереди как опубликованную и сохраняет message_id из канала."""
    rows = _supabase_request(
        "PATCH",
        query_params={"id": f"eq.{post_id}"},
        payload={
            "status": "published",
            "published_message_id": int(published_message_id),
            "error_text": None,
        },
        prefer="return=representation",
    )
    return rows[0] if isinstance(rows, list) and rows else None


def mark_post_failed(
    post_id: int | str,
    error_text: str,
) -> dict[str, Any] | None:
    """Помечает запись как failed и сохраняет текст ошибки."""
    rows = _supabase_request(
        "PATCH",
        query_params={"id": f"eq.{post_id}"},
        payload={
            "status": "failed",
            "error_text": (error_text or "")[:1000],
        },
        prefer="return=representation",
    )
    return rows[0] if isinstance(rows, list) and rows else None


def cancel_pending_post(post_id: int | str) -> bool:
    """Отменяет ожидающий пост (status = 'canceled'). Возвращает True, если запись обновлена."""
    rows = _supabase_request(
        "PATCH",
        query_params={
            "id": f"eq.{post_id}",
            "status": "eq.pending",
        },
        payload={"status": "canceled"},
        prefer="return=representation",
    )
    return bool(isinstance(rows, list) and rows)
