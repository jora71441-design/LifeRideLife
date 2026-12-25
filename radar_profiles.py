"""Личный кабинет, «Вело-радар», матчинг и аналитика спроса на базе Supabase (lrl_user_profiles).

Использует только стандартную библиотеку Python (urllib.request) и хелперы из
opencycle_pipeline.py / supabase_queue.py без тяжёлых внешних зависимостей.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Iterable

from opencycle_pipeline import (
    ALLOWED_CLASS_TAGS,
    CANONICAL_BIKE_TYPES,
    detect_is_carbon,
    detect_is_electronic,
    extract_supplier_price_rub,
    format_rub_price,
    resolve_bike_type,
)
from supabase_queue import get_supabase_config, is_supabase_configured

PROFILES_TABLE_NAME = "lrl_user_profiles"
MIN_HEIGHT_CM = 140
MAX_HEIGHT_CM = 215
MIN_INSEAM_CM = 50
MAX_INSEAM_CM = 115
HEIGHT_TOLERANCE_CM = 2
BUDGET_FLEX_PERCENT = 110  # +10% люфт бюджета (price_rub * 100 <= budget_max * 110)
INIT_DATA_MAX_AGE_SECONDS = 86400

BIKEPACKING_TASK_KEY = "bikepacking"
BIKEPACKING_MATCH_TYPES = frozenset({"гравел", "туринг"})

ALLOWED_SURFACES = frozenset({"road", "asphalt_gravel", "gravel_asphalt", "gravel"})
ALLOWED_RIDING_STYLES = frozenset({"comfort_endurance", "sport_endurance", "race"})

# Синхронизировано с opencycle_pipeline.py и Mini App (короткий ASCII-код -> (канонический класс, подпись))
RADAR_CLASS_OPTIONS: tuple[tuple[str, str, str], ...] = (
    ("road", "шоссер", "Шоссер"),
    ("aero", "аэрошоссер", "Аэрошоссер"),
    ("endurance", "эндуранс", "Эндуранс"),
    ("race_endurance", "гоночныйэндуранс", "Гоночный эндуранс"),
    ("gravel", "гравел", "Гравел"),
    ("cx", "кроссач", "Кроссач"),
    ("touring", "туринг", "Туринг"),
)

CLASS_CODE_TO_VALUE: dict[str, str] = {code: val for code, val, _ in RADAR_CLASS_OPTIONS}
CLASS_VALUE_TO_LABEL: dict[str, str] = {val: label for _, val, label in RADAR_CLASS_OPTIONS}

RADAR_TASK_OPTIONS: tuple[tuple[str, str, str], ...] = (
    ("bikepacking", BIKEPACKING_TASK_KEY, "🎒 Байкпакинг"),
)
TASK_CODE_TO_VALUE: dict[str, str] = {code: val for code, val, _ in RADAR_TASK_OPTIONS}
TASK_VALUE_TO_LABEL: dict[str, str] = {
    BIKEPACKING_TASK_KEY: "🎒 Байкпакинг",
    "long_distance": "Длинные дистанции",
    "faster_asphalt": "Быстрее на асфальте",
}

RADAR_BUDGET_OPTIONS: tuple[tuple[str, int | None, str], ...] = (
    ("150000", 150_000, "до 150 000 ₽"),
    ("250000", 250_000, "до 250 000 ₽"),
    ("400000", 400_000, "до 400 000 ₽"),
    ("none", None, "Без ограничений"),
)


# --- Проверка подписи Telegram WebApp initData (HMAC-SHA256) ---


def verify_telegram_init_data(
    init_data: str,
    bot_token: str,
    *,
    max_age_seconds: int = INIT_DATA_MAX_AGE_SECONDS,
    now_ts: int | None = None,
) -> dict[str, Any]:
    """Проверяет подпись Telegram.WebApp.initData через HMAC-SHA256 (BOT_TOKEN).

    Возвращает словарь с проверенными полями telegram_id, username, first_name, auth_date, user.
    При любой ошибке подписи, формата или истечения срока выбрасывает ValueError.
    """
    raw_init = (init_data or "").strip()
    token = (bot_token or "").strip()
    if not raw_init:
        raise ValueError("Отсутствуют данные авторизации Telegram initData.")
    if not token:
        raise ValueError("Сервер не настроен: отсутствует токен помощника.")

    pairs = urllib.parse.parse_qsl(raw_init, keep_blank_values=True, strict_parsing=False)
    if not pairs:
        raise ValueError("Некорректный формат Telegram initData.")

    received_hash = ""
    check_parts: list[str] = []
    params_map: dict[str, str] = {}
    for key, val in pairs:
        if key == "hash":
            received_hash = val
        else:
            check_parts.append(f"{key}={val}")
            params_map[key] = val

    if not received_hash:
        raise ValueError("В initData отсутствует поле hash.")

    check_parts.sort()
    data_check_string = "\n".join(check_parts)

    secret_key = hmac.new(b"WebAppData", token.encode("utf-8"), hashlib.sha256).digest()
    expected_hash = hmac.new(
        secret_key,
        data_check_string.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(expected_hash, received_hash.lower()):
        raise ValueError("Недействительная подпись Telegram initData.")

    auth_date_int: int | None = None
    if "auth_date" in params_map and params_map["auth_date"]:
        try:
            auth_date_int = int(params_map["auth_date"])
        except ValueError as e:
            raise ValueError("Некорректное поле auth_date в initData.") from e
        if max_age_seconds > 0:
            current_ts = int(time.time()) if now_ts is None else int(now_ts)
            if current_ts - auth_date_int > max_age_seconds:
                raise ValueError("Срок действия сессии Telegram initData истёк.")

    user_raw = params_map.get("user")
    if not user_raw:
        raise ValueError("В initData отсутствуют данные пользователя.")
    try:
        user_obj = json.loads(user_raw)
    except json.JSONDecodeError as e:
        raise ValueError("Некорректный JSON пользователя в initData.") from e

    if not isinstance(user_obj, dict) or not user_obj.get("id"):
        raise ValueError("В initData отсутствует telegram_id пользователя.")

    try:
        telegram_id = int(user_obj["id"])
    except (TypeError, ValueError) as e:
        raise ValueError("Некорректный telegram_id в initData.") from e

    return {
        "telegram_id": telegram_id,
        "username": (str(user_obj.get("username") or "").lstrip("@") or None),
        "first_name": (str(user_obj.get("first_name") or "").strip() or None),
        "auth_date": auth_date_int,
        "user": user_obj,
    }


# --- HTTP/REST-клиент Supabase для lrl_user_profiles ---


def _profiles_request(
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

    url = f"{base_url}/rest/v1/{PROFILES_TABLE_NAME}"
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


def get_user_profile(telegram_id: int) -> dict[str, Any] | None:
    """Загружает профиль пользователя по telegram_id."""
    rows = _profiles_request(
        "GET",
        query_params={
            "select": "*",
            "telegram_id": f"eq.{int(telegram_id)}",
            "limit": "1",
        },
    )
    if isinstance(rows, list) and rows:
        return rows[0]
    return None


def upsert_user_profile(profile: dict[str, Any]) -> dict[str, Any]:
    """Создаёт или обновляет профиль пользователя в lrl_user_profiles."""
    now_iso = datetime.now(timezone.utc).isoformat()
    budget_raw = profile.get("budget_max")
    budget_val = int(budget_raw) if budget_raw not in (None, "", 0) else None
    height_raw = profile.get("height_cm")
    height_val = int(height_raw) if height_raw not in (None, "") else None

    bike_types = [
        normalize_bike_type_value(t)
        for t in (profile.get("bike_types") or [])
        if normalize_bike_type_value(t)
    ]
    tasks = [
        normalize_task_value(t)
        for t in (profile.get("tasks") or [])
        if normalize_task_value(t)
    ]

    payload: dict[str, Any] = {
        "telegram_id": int(profile["telegram_id"]),
        "username": (profile.get("username") or "").lstrip("@") or None,
        "first_name": (profile.get("first_name") or "").strip() or None,
        "height_cm": height_val,
        "budget_max": budget_val,
        "bike_types": list(dict.fromkeys(bike_types)),
        "tasks": list(dict.fromkeys(tasks)),
        "only_carbon": bool(profile.get("only_carbon", False)),
        "only_electronic": bool(profile.get("only_electronic", False)),
        "radar_active": bool(profile.get("radar_active", True)),
        "marketing_opt_in": bool(profile.get("marketing_opt_in", True)),
        "is_blocked": bool(profile.get("is_blocked", False)),
        "updated_at": now_iso,
    }

    if "inseam_cm" in profile:
        inseam_raw = profile.get("inseam_cm")
        payload["inseam_cm"] = int(inseam_raw) if inseam_raw not in (None, "", 0) else None
    if "surface" in profile:
        surface_clean = str(profile.get("surface") or "").strip().lower()
        payload["surface"] = surface_clean if surface_clean in ALLOWED_SURFACES else None
    if "riding_style" in profile:
        style_clean = str(profile.get("riding_style") or "").strip().lower()
        payload["riding_style"] = style_clean if style_clean in ALLOWED_RIDING_STYLES else None

    rows = _profiles_request(
        "POST",
        query_params={"on_conflict": "telegram_id"},
        payload=payload,
        prefer="resolution=merge-duplicates,return=representation",
    )
    if isinstance(rows, list) and rows:
        return rows[0]
    return payload


def set_radar_active(telegram_id: int, active: bool) -> dict[str, Any] | None:
    """Переключает radar_active (пауза / включение) для профиля."""
    payload: dict[str, Any] = {
        "radar_active": bool(active),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    if active:
        payload["is_blocked"] = False

    rows = _profiles_request(
        "PATCH",
        query_params={"telegram_id": f"eq.{int(telegram_id)}"},
        payload=payload,
        prefer="return=representation",
    )
    if isinstance(rows, list) and rows:
        return rows[0]
    return None


def mark_user_blocked(telegram_id: int) -> bool:
    """Помечает пользователя как заблокировавшего помощника (is_blocked = true)."""
    rows = _profiles_request(
        "PATCH",
        query_params={"telegram_id": f"eq.{int(telegram_id)}"},
        payload={
            "is_blocked": True,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
        prefer="return=representation",
    )
    return isinstance(rows, list) and len(rows) > 0


def list_active_radar_profiles() -> list[dict[str, Any]]:
    """Возвращает все профили с активным радаром и без блокировки (radar_active=true, is_blocked=false)."""
    rows = _profiles_request(
        "GET",
        query_params={
            "select": "*",
            "radar_active": "eq.true",
            "is_blocked": "eq.false",
        },
    )
    return list(rows) if isinstance(rows, list) else []


# --- Нормализация параметров и валидация ---


def parse_height_input(text: str) -> int | None:
    """Извлекает рост пользователя в см и валидирует диапазон 140–215."""
    cleaned = (text or "").strip().lower()
    if not cleaned:
        return None
    m = re.fullmatch(r"(\d{3})\s*(?:см|cm)?\.?", cleaned)
    if not m:
        return None
    val = int(m.group(1))
    if MIN_HEIGHT_CM <= val <= MAX_HEIGHT_CM:
        return val
    return None


def normalize_bike_type_value(raw: Any) -> str | None:
    """Приводит название класса байка к каноническому виду проекта."""
    if not raw:
        return None
    clean = str(raw).strip().lower().lstrip("#")
    if not clean:
        return None
    if clean in CLASS_CODE_TO_VALUE:
        return CLASS_CODE_TO_VALUE[clean]
    mapped = ALLOWED_CLASS_TAGS.get(clean)
    if mapped:
        return mapped.lstrip("#")
    for key, tag in ALLOWED_CLASS_TAGS.items():
        if key in clean:
            return tag.lstrip("#")
    if clean in CANONICAL_BIKE_TYPES:
        return clean
    return None


def normalize_task_value(raw: Any) -> str | None:
    """Приводит задачу к каноническому виду ('bikepacking', 'long_distance', 'faster_asphalt')."""
    if not raw:
        return None
    clean = str(raw).strip().lower().lstrip("#")
    if not clean:
        return None
    if clean in ("bikepacking", "байкпакинг", "туризм и байкпакинг", "🎒 байкпакинг"):
        return BIKEPACKING_TASK_KEY
    if clean in ("long_distance", "longdistance", "длинные дистанции"):
        return "long_distance"
    if clean in ("faster_asphalt", "fasterasphalt", "быстрее на асфальте"):
        return "faster_asphalt"
    if clean in TASK_CODE_TO_VALUE:
        return TASK_CODE_TO_VALUE[clean]
    return clean


def has_bikepacking_task(tasks: Iterable[Any] | None) -> bool:
    for item in tasks or ():
        if normalize_task_value(item) == BIKEPACKING_TASK_KEY:
            return True
    return False


# --- Формула матчинга поста и профиля «Вело-радара» ---


def match_post_to_profile(
    profile: dict[str, Any],
    post_meta: dict[str, Any],
    *,
    require_active: bool = True,
) -> bool:
    """Проверяет, подходит ли пост/велосипед под профиль «Вело-радара».

    Правила:
    - Активность (если require_active=True): radar_active=True и is_blocked=False.
    - Рост: height_cm попадает в [height_min - 2, height_max + 2] (если задан рост у поста и профиля).
    - Класс / задачи: bike_type входит в bike_types пользователя, ИЛИ выбрана задача «Байкпакинг»
      и bike_type — гравел/туринг. Если bike_types и задача байкпакинга не заданы — подходит любой класс.
    - Бюджет: budget_max is None или price_rub <= budget_max * 1.10 (точная целочисленная проверка).
    - Флаги: only_carbon -> is_carbon=True; only_electronic -> is_electronic=True.
    """
    if require_active:
        if not profile.get("radar_active") or profile.get("is_blocked"):
            return False

    # 1. Рост (±2 см)
    user_height = profile.get("height_cm")
    h_min = post_meta.get("height_min")
    h_max = post_meta.get("height_max")
    if user_height is not None and (h_min is not None or h_max is not None):
        uh = int(user_height)
        if h_min is not None and h_max is not None:
            lo, hi = int(h_min), int(h_max)
            if lo > hi:
                lo, hi = hi, lo
            if not (lo - HEIGHT_TOLERANCE_CM <= uh <= hi + HEIGHT_TOLERANCE_CM):
                return False
        elif h_min is not None:
            if uh < int(h_min) - HEIGHT_TOLERANCE_CM:
                return False
        elif h_max is not None:
            if uh > int(h_max) + HEIGHT_TOLERANCE_CM:
                return False

    # 2. Класс / задачи
    user_types = {
        t for t in (normalize_bike_type_value(x) for x in (profile.get("bike_types") or [])) if t
    }
    user_tasks = {
        t for t in (normalize_task_value(x) for x in (profile.get("tasks") or [])) if t
    }
    if user_types or BIKEPACKING_TASK_KEY in user_tasks:
        allowed_types = set(user_types)
        if BIKEPACKING_TASK_KEY in user_tasks:
            allowed_types.update(BIKEPACKING_MATCH_TYPES)

        post_types: set[str] = set()
        raw_post_type = post_meta.get("bike_type")
        if raw_post_type:
            norm_pt = normalize_bike_type_value(raw_post_type)
            if norm_pt:
                post_types.add(norm_pt)
        for extra_type in post_meta.get("bike_types") or ():
            norm_et = normalize_bike_type_value(extra_type)
            if norm_et:
                post_types.add(norm_et)

        if not (post_types & allowed_types):
            return False

    # 3. Бюджет (+10% люфт)
    budget_max = profile.get("budget_max")
    if budget_max is not None and int(budget_max) > 0:
        price_rub = post_meta.get("price_rub")
        if price_rub is None:
            return False
        if int(price_rub) * 100 > int(budget_max) * BUDGET_FLEX_PERCENT:
            return False

    # 4. Флаги карбон / электроника
    if profile.get("only_carbon") and not bool(post_meta.get("is_carbon")):
        return False
    if profile.get("only_electronic") and not bool(post_meta.get("is_electronic")):
        return False

    return True


def is_telegram_forbidden_error(exc: Exception) -> bool:
    """Определяет ошибку 403 Forbidden (пользователь заблокировал помощника)."""
    cls_name = type(exc).__name__.lower()
    if "forbidden" in cls_name:
        return True
    if getattr(exc, "status_code", None) == 403 or getattr(exc, "error_code", None) == 403:
        return True
    msg = str(exc).lower()
    return (
        "403" in msg
        or "forbidden" in msg
        or "blocked by the user" in msg
        or "user is deactivated" in msg
    )


# --- Матчинг по актуальному каталогу products.json (из наличия) ---


def extract_catalog_item_metadata(item: dict[str, Any]) -> dict[str, Any]:
    """Извлекает структурированные метаданные байка из записи products.json."""
    title = str(item.get("title") or "")
    raw_text = str(item.get("rawText") or "")
    tags = [str(t) for t in (item.get("tags") or [])]
    tags_lower = [t.lower() for t in tags]
    combined_text = f"{title}\n{raw_text}"

    # Наличие: строго в наличии (не под заказ и не под выкуп)
    in_stock = (
        "#вналичии" in tags_lower
        or ("в наличии" in raw_text.lower() and "#подзаказ" not in tags_lower and "#подвыкуп" not in tags_lower)
    )

    # Рост: сначала точный диапазон из заголовка/текста, затем fallback на хэштеги #170_180cm
    height_min: int | None = None
    height_max: int | None = None
    h_match = re.search(
        r"(?:на\s+рост:?|рост:?)\s*(\d{3})\s*[-–—]\s*(\d{3})",
        combined_text,
        flags=re.IGNORECASE,
    )
    if h_match:
        lo, hi = int(h_match.group(1)), int(h_match.group(2))
        height_min, height_max = (lo, hi) if lo <= hi else (hi, lo)
    else:
        bucket_ranges: list[tuple[int, int]] = []
        for t in tags_lower:
            bm = re.fullmatch(r"#(\d{3})_(\d{3})cm", t)
            if bm:
                bucket_ranges.append((int(bm.group(1)), int(bm.group(2))))
        if bucket_ranges:
            height_min = min(b[0] for b in bucket_ranges)
            height_max = max(b[1] for b in bucket_ranges)

    # Цена в рублях
    price_rub: int | None = None
    price_field = str(item.get("price") or "")
    if price_field and "запрос" not in price_field.lower():
        digits = re.sub(r"[^\d]", "", price_field)
        if digits:
            val = int(digits)
            if 10_000 <= val <= 10_000_000:
                price_rub = val
    if price_rub is None:
        price_rub = extract_supplier_price_rub(raw_text)

    # Классы байка (все теги класса + resolved bike_type)
    bike_types_found: list[str] = []
    for t in tags_lower:
        norm = normalize_bike_type_value(t)
        if norm and norm not in bike_types_found:
            bike_types_found.append(norm)
    resolved_type = resolve_bike_type(
        bike_classes=tags_lower,
        bike_type_title=title,
        source_text=raw_text,
    )
    if resolved_type and resolved_type not in bike_types_found:
        bike_types_found.insert(0, resolved_type)

    # Электроника и карбон
    is_electronic = detect_is_electronic(
        groupset_text="",
        source_text=f"{raw_text} {' '.join(tags_lower)}",
    )
    frame_match = re.search(r"[–—-]\s*фреймсет:\s*([^\n;]+)", raw_text, flags=re.IGNORECASE)
    spec_frameset = frame_match.group(1) if frame_match else ""
    is_carbon = detect_is_carbon(
        spec_frameset=spec_frameset,
        headline=title,
        llm_is_carbon=("#карбон" in tags_lower or "#carbon" in tags_lower),
    )

    return {
        "in_stock": in_stock,
        "height_min": height_min,
        "height_max": height_max,
        "price_rub": price_rub,
        "bike_type": resolved_type,
        "bike_types": bike_types_found,
        "is_electronic": is_electronic,
        "is_carbon": is_carbon,
    }


def find_matching_catalog_bikes(
    profile: dict[str, Any],
    catalog_items: Iterable[dict[str, Any]],
    limit: int = 3,
) -> list[dict[str, Any]]:
    """Подбирает до `limit` подходящих велосипедов из наличия по актуальному каталогу products.json."""
    matches: list[tuple[int, dict[str, Any]]] = []
    for item in catalog_items:
        cat = str(item.get("category") or "bikes").lower()
        tags_lower = [str(t).lower() for t in (item.get("tags") or [])]
        if cat != "bikes" or "#отзыв" in tags_lower or "#гайд" in tags_lower:
            continue

        meta = extract_catalog_item_metadata(item)
        if not meta["in_stock"]:
            continue

        if match_post_to_profile(profile, meta, require_active=False):
            try:
                sort_id = int(item.get("id") or 0)
            except (TypeError, ValueError):
                sort_id = 0
            matches.append((sort_id, item))

    # Свежие посты первыми
    matches.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in matches[:limit]]


# --- Форматирование текстов (кабинет, уведомления, /demand) ---


def format_budget_label(budget_max: int | None) -> str:
    if budget_max is None or int(budget_max) <= 0:
        return "без ограничений"
    return f"до {format_rub_price(int(budget_max))} ₽"


def format_profile_classes_label(profile: dict[str, Any]) -> str:
    parts: list[str] = []
    for b_type in profile.get("bike_types") or []:
        norm = normalize_bike_type_value(b_type)
        if norm:
            parts.append(CLASS_VALUE_TO_LABEL.get(norm, norm))
    for task in profile.get("tasks") or []:
        norm_t = normalize_task_value(task)
        if norm_t:
            parts.append(TASK_VALUE_TO_LABEL.get(norm_t, norm_t))
    return ", ".join(dict.fromkeys(parts)) if parts else "любой класс"


def format_profile_preferences_label(profile: dict[str, Any]) -> str:
    prefs: list[str] = []
    if profile.get("only_carbon"):
        prefs.append("только карбон")
    if profile.get("only_electronic"):
        prefs.append("только электроника")
    return ", ".join(prefs) if prefs else "без особых требований"


def format_cabinet_text(profile: dict[str, Any] | None) -> str:
    """Формирует HTML-текст экрана «👤 Мой кабинет»."""
    lines = [
        "👤 <b>Мой кабинет Life Ride Life</b>\n",
        "🎁 <b>Клубный сертификат Abhaz Band</b>\n"
        "🔒 Разблокируется при покупке велосипеда — даёт право скидок на кемпы и продукцию Abhaz Band, а также дружеских клубов и магазинов.\n",
    ]

    if not profile:
        lines.extend(
            [
                "📡 <b>Вело-радар:</b> ⚪ не настроен",
                "Настрой свой рост, класс байка и бюджет — помощник сразу подберёт варианты из наличия и будет первым присылать новые посты под твои параметры.",
            ]
        )
        return "\n".join(lines)

    status_label = "🟢 Активен" if profile.get("radar_active") else "⏸ На паузе"
    height_val = profile.get("height_cm")
    height_str = f"{height_val} см" if height_val else "не указан"
    inseam_val = profile.get("inseam_cm")
    classes_str = format_profile_classes_label(profile)
    budget_str = format_budget_label(profile.get("budget_max"))
    prefs_str = format_profile_preferences_label(profile)

    lines.append(f"📡 <b>Вело-радар:</b> {status_label}")
    lines.append(f"• Рост: <b>{html.escape(height_str)}</b>")
    if inseam_val:
        lines.append(f"• Инсим: <b>{html.escape(f'{inseam_val} см')}</b>")
    lines.extend(
        [
            f"• Классы и задачи: <b>{html.escape(classes_str)}</b>",
            f"• Бюджет: <b>{html.escape(budget_str)}</b>",
            f"• Пожелания: <b>{html.escape(prefs_str)}</b>",
        ]
    )
    return "\n".join(lines)


def format_radar_match_notification(
    profile: dict[str, Any],
    post_meta: dict[str, Any],
    title: str,
    post_link: str,
) -> str:
    """Формирует HTML-текст точечного уведомления пользователю о новом подходящем посте."""
    param_parts: list[str] = []
    if profile.get("height_cm"):
        param_parts.append(f"{int(profile['height_cm'])} см")
    param_parts.append(format_profile_classes_label(profile))
    param_parts.append(format_budget_label(profile.get("budget_max")))
    params_str = ", ".join(param_parts)

    price_rub = post_meta.get("price_rub")
    price_line = f"💰 Цена: <b>{format_rub_price(int(price_rub))} ₽</b>\n" if price_rub else ""
    clean_title = (title or "Новый велосипед Life Ride Life").strip()

    return (
        f"🎯 Нашёл вариант под твои параметры ({html.escape(params_str)})\n\n"
        f"🚲 <b>{html.escape(clean_title)}</b>\n"
        f"{price_line}"
        f"🔗 {html.escape(post_link)}"
    )


def format_instant_matches_text(matched_bikes: list[dict[str, Any]]) -> str:
    """Формирует текст мгновенного подбора из наличия сразу после сохранения «Вело-радара»."""
    lines = ["✅ <b>Вело-радар сохранён и включён!</b>\n"]
    if matched_bikes:
        lines.append("🔥 <b>Подходящие варианты из наличия прямо сейчас:</b>")
        for idx, bike in enumerate(matched_bikes, start=1):
            title = html.escape(str(bike.get("title") or "Велосипед Life Ride Life"))
            price = html.escape(str(bike.get("price") or "По запросу"))
            post_url = html.escape(str(bike.get("postUrl") or "https://t.me/LifeRideLife"))
            lines.append(f'{idx}. <a href="{post_url}">{title}</a> — <b>{price}</b>')
        lines.append("")
    else:
        lines.append("Сейчас в наличии нет точного совпадения по всем твоим параметрам.\n")

    lines.append("📡 Как только выйдет новый вариант под тебя — пришлю первым.")
    return "\n".join(lines)


def _height_bucket_label(height_cm: int) -> str:
    if height_cm < 150:
        return "до 150 см"
    if height_cm < 160:
        return "150–160 см"
    if height_cm < 170:
        return "160–170 см"
    if height_cm < 180:
        return "170–180 см"
    if height_cm < 190:
        return "180–190 см"
    if height_cm < 200:
        return "190–200 см"
    return "200+ см"


def _budget_bucket_label(budget_max: int | None) -> str:
    if budget_max is None or int(budget_max) <= 0:
        return "Без ограничений"
    val = int(budget_max)
    if val <= 150_000:
        return "до 150 000 ₽"
    if val <= 250_000:
        return "до 250 000 ₽"
    if val <= 400_000:
        return "до 400 000 ₽"
    return f"до {format_rub_price(val)} ₽"


def build_demand_report(profiles: list[dict[str, Any]]) -> str:
    """Формирует HTML-сводку живого спроса для админ-команды /demand."""
    active = [p for p in profiles if p.get("radar_active") and not p.get("is_blocked")]
    total = len(active)
    if total == 0:
        return "📊 <b>Спрос по «Вело-радару»</b>\n\nАктивных радаров пока нет."

    height_counts: Counter[str] = Counter()
    class_counts: Counter[str] = Counter()
    budget_counts: Counter[str] = Counter()
    carbon_count = 0
    electronic_count = 0

    for prof in active:
        if prof.get("height_cm"):
            height_counts[_height_bucket_label(int(prof["height_cm"]))] += 1

        has_specific_interest = False
        for bt in prof.get("bike_types") or []:
            norm = normalize_bike_type_value(bt)
            if norm:
                class_counts[CLASS_VALUE_TO_LABEL.get(norm, norm)] += 1
                has_specific_interest = True
        for task in prof.get("tasks") or []:
            norm_t = normalize_task_value(task)
            if norm_t:
                class_counts[TASK_VALUE_TO_LABEL.get(norm_t, norm_t)] += 1
                has_specific_interest = True
        if not has_specific_interest:
            class_counts["Любой класс"] += 1

        budget_counts[_budget_bucket_label(prof.get("budget_max"))] += 1
        if prof.get("only_carbon"):
            carbon_count += 1
        if prof.get("only_electronic"):
            electronic_count += 1

    lines = [
        "📊 <b>Аналитика живого спроса («Вело-радар»)</b>\n",
        f"📡 Всего активных радаров: <b>{total}</b>",
        f"• Только карбон: <b>{carbon_count}</b> | Только электроника: <b>{electronic_count}</b>\n",
        "📏 <b>Топ диапазонов роста:</b>",
    ]
    if height_counts:
        for label, cnt in height_counts.most_common(6):
            lines.append(f"— {html.escape(label)}: <b>{cnt}</b>")
    else:
        lines.append("— нет данных")

    lines.append("\n🚲 <b>Топ классов и задач:</b>")
    for label, cnt in class_counts.most_common(8):
        lines.append(f"— {html.escape(label)}: <b>{cnt}</b>")

    lines.append("\n💰 <b>Распределение по бюджетам:</b>")
    budget_order = ["до 150 000 ₽", "до 250 000 ₽", "до 400 000 ₽", "Без ограничений"]
    printed_budgets: set[str] = set()
    for b_label in budget_order:
        if b_label in budget_counts:
            lines.append(f"— {html.escape(b_label)}: <b>{budget_counts[b_label]}</b>")
            printed_budgets.add(b_label)
    for b_label, cnt in budget_counts.most_common():
        if b_label not in printed_budgets:
            lines.append(f"— {html.escape(b_label)}: <b>{cnt}</b>")

    return "\n".join(lines)
