"""Автоматический конвейер подготовки карточек велосипедов (OpenCycle -> Life Ride Life).

Возможности:
1. Анализ пересланного поста через Gemini API с Google Search grounding
   (сверка ETT и геометрии по модели и году выпуска).
2. Строгий расчёт цены (+15 000 р. к цене поставщика), определение статуса
   наличия, валидация и генерация хэштегов под фильтры Mini App (export_posts.py).
3. Генерация студийного фото велосипеда (Image-to-Image через Gemini Image API)
   на тёмном матовом графитовом фоне #0E1012 с последующим наложением логотипа
   images/logo_lrl.png средствами Pillow.
4. Запуск GitHub Actions workflow (update.yml) для автообновления products.json.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image

logger = logging.getLogger(__name__)

# --- Константы проекта ---

PRICE_MARKUP_RUB = 15_000
MAX_CAPTION_LENGTH = 1000
TELEGRAM_CAPTION_HARD_LIMIT = 1024

DEFAULT_TEXT_MODELS = (
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
)

DEFAULT_IMAGE_MODELS = (
    "gemini-2.5-flash-image",
    "gemini-3.1-flash-image-preview",
    "gemini-2.0-flash-exp-image-generation",
)

GITHUB_OWNER = os.getenv("GITHUB_OWNER", "jora71441-design")
GITHUB_REPO = os.getenv("GITHUB_REPO", "LifeRideLife")
GITHUB_WORKFLOW_FILE = os.getenv("GITHUB_WORKFLOW_FILE", "update.yml")

REPO_ROOT = Path(__file__).resolve().parent
DEFAULT_LOGO_PATH = REPO_ROOT / "images" / "logo_lrl.png"

# Канонические статусы наличия (строго совпадают с фильтрами Mini App)
AVAILABILITY_MAP: dict[str, tuple[str, str]] = {
    "in_stock": ("В наличии", "#вналичии"),
    "on_order": ("Под заказ", "#подзаказ"),
    "buyout": ("Под выкуп", "#подвыкуп"),
}

# Диапазоны роста (СТРОГО латиница 'cm'!)
HEIGHT_BUCKETS: tuple[tuple[int, int, str], ...] = (
    (150, 160, "#150_160cm"),
    (160, 170, "#160_170cm"),
    (170, 180, "#170_180cm"),
    (180, 190, "#180_190cm"),
    (190, 200, "#190_200cm"),
)

# Канонические хэштеги классов байка
ALLOWED_CLASS_TAGS: dict[str, str] = {
    "гравел": "#гравел",
    "грэвел": "#гравел",
    "gravel": "#гравел",
    "гоночныйэндуранс": "#гоночныйэндуранс",
    "гоночный эндуранс": "#гоночныйэндуранс",
    "race endurance": "#гоночныйэндуранс",
    "эндуранс": "#эндуранс",
    "endurance": "#эндуранс",
    "шоссер": "#шоссер",
    "шоссейный": "#шоссер",
    "шоссе": "#шоссер",
    "road": "#шоссер",
    "кроссач": "#кроссач",
    "циклокросс": "#кроссач",
    "cx": "#кроссач",
    "cyclocross": "#кроссач",
    "аэрошоссер": "#аэрошоссер",
    "аэро": "#аэрошоссер",
    "aero": "#аэрошоссер",
}

# Канонические хэштеги брендов (регистр совпадает с index.html)
CANONICAL_BRAND_TAGS: dict[str, str] = {
    "giant": "#giant",
    "liv": "#liv",
    "pinarello": "#Pinarello",
    "canyon": "#canyon",
    "bmc": "#bmc",
    "trek": "#trek",
    "guerciotti": "#Guerciotti",
    "bh": "#BH",
    "focus": "#focus",
    "merida": "#merida",
    "basso": "#basso",
    "ridley": "#ridley",
    "scott": "#scott",
    "surly": "#surly",
    "bianchi": "#bianchi",
    "format": "#format",
    "cube": "#cube",
    "specialized": "#specialized",
    "s-works": "#specialized",
    "sworks": "#specialized",
    "colnago": "#colnago",
    "argon18": "#argon18",
    "argon 18": "#argon18",
    "cinelli": "#cinelli",
    "wilier": "#wilier",
    "seka": "#seka",
    "winspace": "#winspace",
    "cervelo": "#cervelo",
    "cervélo": "#cervelo",
}

# Флаги стран производителей
BRAND_FLAGS: dict[str, str] = {
    "giant": "🇹🇼",
    "liv": "🇹🇼",
    "merida": "🇹🇼",
    "pinarello": "🇮🇹",
    "colnago": "🇮🇹",
    "bianchi": "🇮🇹",
    "wilier": "🇮🇹",
    "basso": "🇮🇹",
    "cinelli": "🇮🇹",
    "guerciotti": "🇮🇹",
    "de rosa": "🇮🇹",
    "canyon": "🇩🇪",
    "focus": "🇩🇪",
    "cube": "🇩🇪",
    "rose": "🇩🇪",
    "storck": "🇩🇪",
    "bmc": "🇨🇭",
    "scott": "🇨🇭",
    "trek": "🇺🇸",
    "specialized": "🇺🇸",
    "s-works": "🇺🇸",
    "cannondale": "🇺🇸",
    "surly": "🇺🇸",
    "santa cruz": "🇺🇸",
    "felt": "🇺🇸",
    "cervelo": "🇨🇦",
    "cervélo": "🇨🇦",
    "argon18": "🇨🇦",
    "argon 18": "🇨🇦",
    "ridley": "🇧🇪",
    "eddy merckx": "🇧🇪",
    "bh": "🇪🇸",
    "orbea": "🇪🇸",
    "mmr": "🇪🇸",
    "lapierre": "🇫🇷",
    "look": "🇫🇷",
    "time": "🇫🇷",
    "van rysel": "🇫🇷",
    "factor": "🇬🇧",
    "ribble": "🇬🇧",
    "seka": "🇨🇳",
    "winspace": "🇨🇳",
    "elves": "🇨🇳",
    "pardus": "🇨🇳",
    "format": "🇷🇺",
}

# Запрещённые теги, которые уводят пост из категории bikes в export_posts.py
FORBIDDEN_BIKE_TAGS = {
    "#продано",
    "#продан",
    "#отзыв",
    "#отзывы",
    "#покупка",
    "#гайд",
    "#гайды",
    "#полезно",
    "#ростовка",
    "#обслуживание",
    "#фреймсет",
    "#kit",
    "#upgrade",
    "#комплект",
    "#запчасти",
    "#компоненты",
    "#групсет",
    "#колеса",
    "#руль",
    "#седло",
}


@dataclass
class PreparedBikePost:
    """Результат работы конвейера OpenCycle."""

    caption: str
    studio_photo_bytes: bytes
    parsed_data: dict[str, Any]
    image_warning: str | None = None
    used_fallback_photo: bool = False


def get_gemini_api_key() -> str:
    return os.getenv("GEMINI_API_KEY", "").strip()


def is_google_search_enabled() -> bool:
    """Google Search grounding отключён по умолчанию (на Free tier даёт 429 RESOURCE_EXHAUSTED).

    При необходимости включается через GEMINI_USE_GOOGLE_SEARCH=1 (с авто-fallback без tools при 429).
    """
    return os.getenv("GEMINI_USE_GOOGLE_SEARCH", "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def _get_text_models() -> list[str]:
    custom = os.getenv("GEMINI_TEXT_MODEL", "").strip()
    models = [custom] if custom else []
    for m in DEFAULT_TEXT_MODELS:
        if m not in models:
            models.append(m)
    return models


def _get_image_models() -> list[str]:
    custom = os.getenv("GEMINI_IMAGE_MODEL", "").strip()
    models = [custom] if custom else []
    for m in DEFAULT_IMAGE_MODELS:
        if m not in models:
            models.append(m)
    return models


# --- Детерминированный парсинг цены, статуса и хэштегов ---


def format_rub_price(price_rub: int) -> str:
    """Форматирует цену в рублях с пробелами между разрядами: 215000 -> '215 000'."""
    return f"{int(price_rub):,}".replace(",", " ")


def apply_markup(supplier_price_rub: int, markup: int = PRICE_MARKUP_RUB) -> int:
    """Строго прибавляет наценку (+15 000 р.) к цене поставщика."""
    return int(supplier_price_rub) + int(markup)


def extract_supplier_price_rub(text: str) -> int | None:
    """Извлекает цену поставщика в рублях из текста пересланного поста."""
    if not text:
        return None

    # Убираем хэштеги, чтобы #150_250к не мешали
    clean = re.sub(r"#[a-zA-Z0-9_а-яА-ЯёЁ]+", " ", text)

    # 1. Явная строка с маркером цены (💰 / Цена / Стоимость / Прайс)
    explicit_patterns = [
        r"(?:💰|цена|стоимость|прайс)\s*[:\-–—]?\s*(\d{1,3}(?:[\s\u00a0\.,]\d{3})+|\d{5,7})\s*(?:₽|руб\.?|рублей|р\.?|rub)?",
        r"(?:💰|цена|стоимость|прайс)\s*[:\-–—]?\s*(\d{2,4})\s*(?:к|k|тыс\.?|т\.?\s*р\.?)\b",
    ]
    for idx, pattern in enumerate(explicit_patterns):
        match = re.search(pattern, clean, re.IGNORECASE)
        if match:
            digits = re.sub(r"[^\d]", "", match.group(1))
            if digits:
                val = int(digits)
                if idx == 1 and val < 5000:
                    val *= 1000
                if 20_000 <= val <= 5_000_000:
                    return val

    # 2. Число с явной валютой (₽, руб, р., к/тыс)
    currency_match = re.search(
        r"(?<!\d)(\d{1,3}(?:[\s\u00a0\.]\d{3})+|\d{5,7})\s*(?:₽|руб\.?|рублей|р\.|rub)\b",
        clean,
        re.IGNORECASE,
    )
    if currency_match:
        val = int(re.sub(r"[^\d]", "", currency_match.group(1)))
        if 20_000 <= val <= 5_000_000:
            return val

    # Вариант без пробела перед 'р' в конце строки/перед знаками препинания (например "185 000р.")
    compact_rub = re.search(
        r"(?<!\d)(\d{1,3}(?:[\s\u00a0\.]\d{3})+|\d{5,7})\s*(?:₽|р(?:\.|\b))",
        clean,
        re.IGNORECASE,
    )
    if compact_rub:
        val = int(re.sub(r"[^\d]", "", compact_rub.group(1)))
        if 20_000 <= val <= 5_000_000:
            return val

    # 3. Тысячи вида "185к" / "185 тыс" / "185 т.р."
    k_match = re.search(
        r"(?<!\d)(\d{2,4})\s*(?:к|k|тыс\.?|т\.?\s*р\.?)(?:\b|$)",
        clean,
        re.IGNORECASE,
    )
    if k_match:
        val = int(k_match.group(1)) * 1000
        if 20_000 <= val <= 5_000_000:
            return val

    # 4. Отдельно стоящее 5–7 значное число с разделителем тысяч (например "185 000")
    spaced_match = re.search(r"(?<!\d)(\d{2,3}[\s\u00a0\.]\d{3})(?!\d)", clean)
    if spaced_match:
        val = int(re.sub(r"[^\d]", "", spaced_match.group(1)))
        if 20_000 <= val <= 5_000_000:
            return val

    return None


def detect_availability_status(
    source_text: str,
    llm_status: str | None = None,
) -> tuple[str, str]:
    """Определяет статус наличия строго из исходного поста.

    Возвращает кортеж (человекочитаемый_статус, хэштег), например:
    ('В наличии', '#вналичии'), ('Под заказ', '#подзаказ'), ('Под выкуп', '#подвыкуп').
    """
    text_lower = (source_text or "").lower()

    # 1. Явные хэштеги в исходном посте
    if "#подвыкуп" in text_lower:
        return AVAILABILITY_MAP["buyout"]
    if "#подзаказ" in text_lower:
        return AVAILABILITY_MAP["on_order"]
    if "#вналичии" in text_lower:
        return AVAILABILITY_MAP["in_stock"]

    # 2. Явные фразы в тексте исходного поста
    if re.search(r"\bпод\s+выкуп\b", text_lower):
        return AVAILABILITY_MAP["buyout"]
    if re.search(
        r"\b(?:под\s+заказ|на\s+заказ|предзаказ|под\s+привоз|выкуп\s+под\s+заказ|доставка\s+под\s+заказ)\b",
        text_lower,
    ):
        return AVAILABILITY_MAP["on_order"]
    if re.search(
        r"\b(?:в\s+наличии|есть\s+в\s+наличии|в\s+москве\s+в\s+наличии|в\s+наличии\s+в)\b",
        text_lower,
    ):
        return AVAILABILITY_MAP["in_stock"]

    # 3. Fallback на классификацию от Gemini (если в посте было нестандартно сформулировано)
    if llm_status:
        norm = llm_status.strip().lower()
        if "выкуп" in norm or norm == "buyout":
            return AVAILABILITY_MAP["buyout"]
        if "заказ" in norm or norm == "on_order":
            return AVAILABILITY_MAP["on_order"]
        if "налич" in norm or norm == "in_stock":
            return AVAILABILITY_MAP["in_stock"]

    # Безопасное значение по умолчанию для OpenCycle-постов без явного маркера
    return AVAILABILITY_MAP["on_order"]


def get_budget_hashtag(final_price_rub: int | None) -> str:
    """Возвращает хэштег бюджета строго с кириллической 'к' под фильтры Mini App."""
    if not final_price_rub or final_price_rub <= 0:
        return "#150_250к"
    if final_price_rub <= 150_000:
        return "#0_150к"
    if final_price_rub <= 250_000:
        return "#150_250к"
    if final_price_rub <= 400_000:
        return "#250_400к"
    if final_price_rub <= 600_000:
        return "#400_600к"
    # Соответствует регексу нормализации export_posts.py (#(\d+_\d+)к$ -> #\1k)
    return "#600_1000к"


def get_height_hashtags(height_min: int | None, height_max: int | None) -> list[str]:
    """Возвращает хэштеги роста строго с латинской 'cm' (#170_180cm и т.п.)."""
    if height_min is None and height_max is None:
        return []
    lo = height_min if height_min is not None else height_max
    hi = height_max if height_max is not None else height_min
    assert lo is not None and hi is not None
    if lo > hi:
        lo, hi = hi, lo

    if hi <= 150:
        return [HEIGHT_BUCKETS[0][2]]
    if lo >= 200:
        return [HEIGHT_BUCKETS[-1][2]]

    matched: list[str] = []
    for b_lo, b_hi, tag in HEIGHT_BUCKETS:
        overlap = min(hi, b_hi) - max(lo, b_lo)
        # Если диапазон заходит в корзину минимум на 2 см (или полностью внутри неё)
        if overlap >= 2 or (lo >= b_lo and hi <= b_hi):
            matched.append(tag)

    # Если диапазон попал ровно на стык (например 179–181 см), включаем обе смежные корзины
    if not matched:
        mid = (lo + hi) / 2
        for b_lo, b_hi, tag in HEIGHT_BUCKETS:
            if b_lo <= mid <= b_hi:
                matched.append(tag)
                break

    # Не более двух смежных тегов, чтобы не перегружать карточку
    return matched[:2]


def normalize_brand_hashtag(brand: str | None) -> str | None:
    if not brand:
        return None
    raw = brand.strip()
    key = re.sub(r"\s+", " ", raw.lower())
    if key in CANONICAL_BRAND_TAGS:
        return CANONICAL_BRAND_TAGS[key]
    compact = re.sub(r"[^a-zа-яё0-9]", "", key)
    if compact in CANONICAL_BRAND_TAGS:
        return CANONICAL_BRAND_TAGS[compact]
    if compact:
        return f"#{compact}"
    return None


def resolve_brand_flag(brand: str | None, llm_flag: str | None = None) -> str:
    if brand:
        key = re.sub(r"\s+", " ", brand.strip().lower())
        if key in BRAND_FLAGS:
            return BRAND_FLAGS[key]
        compact = re.sub(r"[^a-z0-9]", "", key)
        if compact in BRAND_FLAGS:
            return BRAND_FLAGS[compact]
    if llm_flag and llm_flag.strip():
        return llm_flag.strip()
    return "🌍"


def normalize_class_hashtags(bike_classes: list[str] | str | None) -> list[str]:
    if not bike_classes:
        return ["#шоссер"]
    items = [bike_classes] if isinstance(bike_classes, str) else list(bike_classes)
    result: list[str] = []
    for item in items:
        clean = item.strip().lower().lstrip("#")
        mapped = ALLOWED_CLASS_TAGS.get(clean)
        if not mapped:
            for k, v in ALLOWED_CLASS_TAGS.items():
                if k in clean:
                    mapped = v
                    break
        if mapped and mapped not in result:
            result.append(mapped)
    return result[:2] if result else ["#шоссер"]


def detect_drivetrain_hashtags(
    groupset_text: str | None,
    source_text: str = "",
    is_electronic: bool | None = None,
) -> list[str]:
    combined = f"{groupset_text or ''} {source_text or ''}".lower()
    tags: list[str] = []
    if "shimano" in combined or any(
        k in combined for k in ("ultegra", "dura-ace", "dura ace", "105", "grx", "tiagra", "di2")
    ):
        tags.append("#shimano")
    if "sram" in combined or any(
        k in combined for k in ("force", "rival", "apex", "red axs", "axs", "etap")
    ):
        if "#sram" not in tags:
            tags.append("#sram")

    electronic_detected = bool(is_electronic) or bool(
        re.search(r"\b(?:di2|axs|etap|eps|eds|электро|electronic)\b", combined)
    )
    if electronic_detected:
        tags.append("#электро")
    return tags


def build_hashtags(
    final_price_rub: int | None,
    availability_tag: str,
    height_min: int | None,
    height_max: int | None,
    bike_classes: list[str] | str | None,
    brand: str | None,
    groupset_text: str | None,
    source_text: str = "",
    is_electronic: bool | None = None,
) -> str:
    """Собирает строку хэштегов строго по правилам Mini App Life Ride Life."""
    tags: list[str] = []

    def _add(tag: str | None) -> None:
        if not tag:
            return
        t = tag.strip()
        if not t.startswith("#"):
            t = f"#{t}"
        if t.lower() in FORBIDDEN_BIKE_TAGS:
            return
        if all(existing.lower() != t.lower() for existing in tags):
            tags.append(t)

    _add(get_budget_hashtag(final_price_rub))
    _add(availability_tag)
    for h_tag in get_height_hashtags(height_min, height_max):
        _add(h_tag)
    for c_tag in normalize_class_hashtags(bike_classes):
        _add(c_tag)
    _add(normalize_brand_hashtag(brand))
    for d_tag in detect_drivetrain_hashtags(groupset_text, source_text, is_electronic):
        _add(d_tag)

    return f"{' '.join(tags)} #liferidelife @LifeRideLife".strip()


# --- Форматирование шаблона и строгий лимит <= 1000 символов ---


def _sanitize_for_catalog_parser(text: str) -> str:
    """Убирает слова, способные ошибочно сменить категорию в export_posts.py."""
    if not text:
        return ""
    cleaned = re.sub(r"\bотзыв(?:ы|а|е|ом|ов)?\b", "мнение", text, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bгайд(?:ы|а|е|ом|ов)?\b", "обзор", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _format_stars(value: Any) -> str:
    try:
        count = int(value)
    except (TypeError, ValueError):
        count = 5
    count = max(1, min(5, count))
    return "⭐" * count


def _truncate_clean(text: str, max_len: int) -> str:
    text = text.strip()
    if max_len <= 0:
        return ""
    if len(text) <= max_len:
        return text
    if max_len <= 3:
        return text[:max_len]
    cut = text[: max_len - 1].rsplit(" ", 1)[0].rstrip(".,;:—–- ")
    if not cut:
        cut = text[: max_len - 1].rstrip()
    return f"{cut}…"


def _compress_info_text(info_text: str, max_len: int) -> str:
    """Сжимает блок ℹ️: сначала до первого предложения, затем аккуратно по словам."""
    text = info_text.strip()
    if len(text) <= max_len:
        return text

    # Пробуем оставить только первое ёмкое предложение
    sentences = re.split(r"(?<=[.!?])\s+", text)
    if len(sentences) > 1 and len(sentences[0].strip()) <= max_len:
        return sentences[0].strip().rstrip(".")

    return _truncate_clean(text, max_len).rstrip(".")


def format_post_caption(data: dict[str, Any], source_text: str = "") -> str:
    """Формирует текст поста строго по компактному шаблону (<= 1000 символов)."""
    availability_label, availability_tag = detect_availability_status(
        source_text, data.get("availability_status")
    )

    final_price_rub = data.get("final_price_rub")
    if final_price_rub is None:
        supplier = data.get("supplier_price_rub") or extract_supplier_price_rub(source_text)
        final_price_rub = apply_markup(supplier) if supplier else None

    price_str = format_rub_price(final_price_rub) if final_price_rub else "по запросу"

    height_min = data.get("height_min")
    height_max = data.get("height_max")
    if height_min and height_max:
        height_range_str = f"{int(height_min)}–{int(height_max)}"
    elif height_min:
        height_range_str = f"{int(height_min)}"
    elif height_max:
        height_range_str = f"{int(height_max)}"
    else:
        height_range_str = "уточняйте"

    brand = (data.get("brand") or "").strip()
    model_name = (data.get("model") or "").strip()
    year = str(data.get("year") or "").strip()
    bike_type_title = (data.get("bike_type_title") or "Шоссейный велосипед").strip()

    # Заголовок: <Тип + Бренд на рост X–Y см> (защищаем от слова 'продан' в первых 40 символах)
    headline = (data.get("headline") or "").strip()
    if not headline:
        brand_part = f" {brand}" if brand and brand.lower() not in bike_type_title.lower() else ""
        if height_range_str != "уточняйте":
            headline = f"{bike_type_title}{brand_part} на рост {height_range_str} см"
        else:
            headline = f"{bike_type_title}{brand_part}".strip()
    headline = re.sub(r"\bпродан[аоы]?\b", "", headline, flags=re.IGNORECASE).strip()
    headline = re.sub(r"\s+", " ", headline)

    # Модель + (Год) + Флаг
    if brand and model_name and not model_name.lower().startswith(brand.lower()):
        full_model = f"{brand} {model_name}"
    else:
        full_model = model_name or brand or "Уточняется"
    if year and year not in full_model and re.fullmatch(r"20\d{2}", year):
        full_model = f"{full_model} ({year})"
    flag = resolve_brand_flag(brand, data.get("country_flag"))

    # Размер рамы + ETT
    frame_size = (data.get("frame_size") or "уточняется").strip()
    ett_cm = str(data.get("ett_cm") or "").strip()
    if ett_cm and "ett" not in frame_size.lower():
        ett_clean = ett_cm.replace("см", "").replace("cm", "").strip()
        size_line = f"{frame_size} (ETT {ett_clean} см)"
    else:
        size_line = frame_size

    # Вес
    weight_raw = str(data.get("weight_kg") or "").strip().lstrip("~≈").strip()
    weight_clean = re.sub(r"\s*кг\.?$", "", weight_raw, flags=re.IGNORECASE).strip()
    weight_str = f"~{weight_clean} кг" if weight_clean else "~уточняется"

    # Состояние и звёзды
    condition_label = (data.get("condition_label") or "отличное").strip().lower()
    stars_frame = _format_stars(data.get("stars_frame", 5))
    stars_drivetrain = _format_stars(data.get("stars_drivetrain", 5))
    stars_wheels = _format_stars(data.get("stars_wheels", 5))

    # Комплектация
    spec_frameset = _sanitize_for_catalog_parser(
        (data.get("spec_frameset") or "карбоновый фреймсет").rstrip(".; ")
    )
    spec_groupset = _sanitize_for_catalog_parser(
        (data.get("spec_groupset") or "уточняется").rstrip(".; ")
    )
    spec_wheels = _sanitize_for_catalog_parser(
        (data.get("spec_wheels") or "уточняется").rstrip(".; ")
    )

    # Описание ℹ️
    info_text = _sanitize_for_catalog_parser(
        (data.get("info_summary") or "Сбалансированный байк для тренировок и быстрых выездов.").strip()
    ).rstrip(".🏁 ")

    # Хэштеги
    hashtags_line = build_hashtags(
        final_price_rub=final_price_rub,
        availability_tag=availability_tag,
        height_min=height_min,
        height_max=height_max,
        bike_classes=data.get("bike_classes"),
        brand=brand,
        groupset_text=spec_groupset,
        source_text=source_text,
        is_electronic=data.get("is_electronic"),
    )

    height_display = f"{height_range_str}± см" if height_range_str != "уточняйте" else "уточняйте"

    def _assemble(fs: str, gr: str, wh: str, info: str) -> str:
        info_line = f"ℹ️ {info}. 🏁" if info else "ℹ️ Отличный вариант для тренировок и стартов. 🏁"
        return (
            f"{headline}\n\n"
            f"🔥 {availability_label}. Доставка по всей РФ.\n"
            f"⚪ Модель: {full_model} {flag}\n"
            f"🧍 На рост: {height_display};\n"
            f"📏 Размер рамы: {size_line};\n"
            f"⚖️ Вес: {weight_str};\n"
            f"🔧 Состояние ({condition_label}):\n"
            f"— рама: {stars_frame}\n"
            f"— навеска: {stars_drivetrain}\n"
            f"— колёса: {stars_wheels}\n"
            f"💰 Цена: {price_str} р.\n"
            f"🔗 Детали: фото по запросу\n\n"
            f"🎁 Именной сертификат с плюшками от Abhaz Band и партнёров.\n\n"
            f"⚙️ Комплектация:\n"
            f"– фреймсет: {fs};\n"
            f"– группа: {gr};\n"
            f"– колёса: {wh}.\n\n"
            f"{info_line}\n"
            f"———\n"
            f"🤝 Подбор велов и запчастей: @Piti4\n"
            f"➡️ Реализация ваших коней.\n"
            f"📲 Помощник // Кемпы Abhaz Band\n\n"
            f"{hashtags_line}"
        )

    caption = _assemble(spec_frameset, spec_groupset, spec_wheels, info_text)

    # Шаг 1 сжатия: автоматически сжимаем блок описания ℹ️ до лимита <= 1000
    if len(caption) > MAX_CAPTION_LENGTH:
        overflow = len(caption) - MAX_CAPTION_LENGTH
        target_info_len = max(25, len(info_text) - overflow)
        compressed_info = _compress_info_text(info_text, target_info_len)
        caption = _assemble(spec_frameset, spec_groupset, spec_wheels, compressed_info)

    # Шаг 2 сжатия (если комплектация оказалась слишком длинной): мягко подрезаем спеки
    if len(caption) > MAX_CAPTION_LENGTH:
        for spec_cap in (85, 65, 48, 35):
            fs_s = _truncate_clean(spec_frameset, spec_cap)
            gr_s = _truncate_clean(spec_groupset, spec_cap)
            wh_s = _truncate_clean(spec_wheels, spec_cap)
            probe = _assemble(fs_s, gr_s, wh_s, "")
            remaining_for_info = MAX_CAPTION_LENGTH - len(probe)
            if remaining_for_info >= 20:
                info_s = _compress_info_text(info_text, remaining_for_info)
                caption = _assemble(fs_s, gr_s, wh_s, info_s)
                if len(caption) <= MAX_CAPTION_LENGTH:
                    break
            else:
                caption = _assemble(fs_s, gr_s, wh_s, "")
                if len(caption) <= MAX_CAPTION_LENGTH:
                    break

    # Абсолютный предохранитель (на случай экстремально длинного заголовка/модели)
    if len(caption) > MAX_CAPTION_LENGTH:
        caption = caption[: MAX_CAPTION_LENGTH - 1].rstrip() + "…"

    return caption


def update_caption_price(caption: str, new_price_rub: int) -> str:
    """Обновляет цену в готовом тексте поста и синхронизирует хэштег бюджета."""
    formatted = format_rub_price(new_price_rub)
    updated = re.sub(
        r"(💰\s*Цена:\s*)([^\n]+)",
        rf"\g<1>{formatted} р.",
        caption,
        count=1,
    )
    new_budget_tag = get_budget_hashtag(new_price_rub)
    budget_pattern = r"#(?:0_150|150_250|250_400|400_600|600_1000|до150)[кk]\b"
    if re.search(budget_pattern, updated, flags=re.IGNORECASE):
        updated = re.sub(budget_pattern, new_budget_tag, updated, count=1, flags=re.IGNORECASE)
    else:
        updated = updated.replace("#liferidelife", f"{new_budget_tag} #liferidelife", 1)
    return updated


def parse_price_edit_input(text: str) -> int | None:
    """Проверяет, является ли ответ администратора просто новой ценой (например '215 000')."""
    stripped = (text or "").strip()
    if not stripped or "\n" in stripped or len(stripped) > 25:
        return None
    match = re.fullmatch(
        r"(?:цена\s*[:\-]?\s*)?(\d{1,3}(?:[\s\u00a0\.]\d{3})+|\d{5,7})\s*(?:₽|руб\.?|р\.?)?",
        stripped,
        flags=re.IGNORECASE,
    )
    if match:
        val = int(re.sub(r"[^\d]", "", match.group(1)))
        if 10_000 <= val <= 10_000_000:
            return val
    k_match = re.fullmatch(r"(\d{2,4})\s*(?:к|k|тыс\.?)", stripped, flags=re.IGNORECASE)
    if k_match:
        val = int(k_match.group(1)) * 1000
        if 10_000 <= val <= 10_000_000:
            return val
    return None


# --- Вызовы Gemini API (текст + Google Search grounding и Image-to-Image) ---


def _build_gemini_endpoint_urls(model: str) -> list[str]:
    custom_base = os.getenv("GEMINI_BASE_URL", "").strip().rstrip("/")
    if custom_base:
        if "aiplatform.googleapis.com" in custom_base and "/publishers/google" not in custom_base:
            if not re.search(r"/v1(?:beta1)?$", custom_base):
                custom_base = f"{custom_base}/v1"
            return [f"{custom_base}/publishers/google/models/{model}:generateContent"]
        return [f"{custom_base}/models/{model}:generateContent"]

    return [
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        f"https://aiplatform.googleapis.com/v1/publishers/google/models/{model}:generateContent",
    ]


def _strip_google_help_urls(msg: str) -> str:
    """Убирает шаблонные ссылки на документацию Google из текста ошибки, чтобы не обрезать суть."""
    cleaned = re.sub(
        r"(?:For more information on this error,\s*head to:|To monitor your current usage,\s*head to:)\s*https?://\S+",
        "",
        msg,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"https?://\S+", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .;\n\t")
    return cleaned


def _extract_gemini_error_summary(raw_body: str, http_code: int | None = None) -> str:
    """Извлекает компактное описание ошибки из JSON-ответа Gemini API.

    При 429 RESOURCE_EXHAUSTED извлекает точную метрику (quotaMetric), limit/quotaValue,
    quotaId и retryDelay из JSON-деталей и текста ответа без обрезки шаблонными ссылками.
    """
    text = (raw_body or "").strip()
    try:
        parsed = json.loads(text)
        err = parsed.get("error") if isinstance(parsed, dict) else None
        if isinstance(err, dict):
            status = (err.get("status") or "").strip()
            msg = (err.get("message") or "").strip()
            details = err.get("details") if isinstance(err.get("details"), list) else []

            # Собираем лимиты из текста message (Google часто указывает 'limit: 0' только в message)
            msg_limits_by_metric: dict[str, str] = {}
            msg_quota_entries: list[str] = []
            for m in re.finditer(
                r"Quota exceeded for metric:\s*([^,\n]+?)(?:,\s*limit:\s*([^,\n]+?))?(?:,\s*model:\s*([^\n]+?))?(?:\n|$)",
                msg,
                flags=re.IGNORECASE,
            ):
                metric_name = m.group(1).strip()
                limit_val = (m.group(2) or "").strip()
                model_name = (m.group(3) or "").strip()
                if metric_name and limit_val:
                    msg_limits_by_metric[metric_name] = limit_val
                parts_m = [f"metric={metric_name}"]
                if limit_val:
                    parts_m.append(f"limit={limit_val}")
                if model_name:
                    parts_m.append(f"model={model_name}")
                msg_quota_entries.append(", ".join(parts_m))

            retry_delay = ""
            detail_quota_entries: list[str] = []
            for item in details:
                if not isinstance(item, dict):
                    continue
                if item.get("retryDelay"):
                    retry_delay = str(item["retryDelay"]).strip()
                violations = item.get("violations")
                if isinstance(violations, list):
                    for v in violations:
                        if not isinstance(v, dict):
                            continue
                        metric_name = str(v.get("quotaMetric") or "").strip()
                        quota_val = v.get("quotaValue")
                        limit_str = (
                            str(quota_val).strip()
                            if quota_val is not None and str(quota_val).strip() != ""
                            else msg_limits_by_metric.get(metric_name, "")
                        )
                        quota_id = str(v.get("quotaId") or "").strip()
                        dims = v.get("quotaDimensions") if isinstance(v.get("quotaDimensions"), dict) else {}
                        dim_model = str(dims.get("model") or "").strip()

                        v_parts: list[str] = []
                        if metric_name:
                            v_parts.append(f"metric={metric_name}")
                        if limit_str != "":
                            v_parts.append(f"limit={limit_str}")
                        if quota_id:
                            v_parts.append(f"quotaId={quota_id}")
                        if dim_model:
                            v_parts.append(f"model={dim_model}")
                        if v_parts:
                            detail_quota_entries.append(", ".join(v_parts))

            if not retry_delay:
                retry_m = re.search(r"retry\s+in\s+([\d\.]+[a-zA-Z]+)", msg, flags=re.IGNORECASE)
                if retry_m:
                    retry_delay = retry_m.group(1).strip()

            quota_entries = detail_quota_entries or msg_quota_entries
            if http_code == 429 or status == "RESOURCE_EXHAUSTED" or quota_entries:
                head = status or "RESOURCE_EXHAUSTED"
                if quota_entries:
                    joined = "; ".join(quota_entries)
                    if retry_delay:
                        joined = f"{joined}; retry={retry_delay}"
                    return f"{head}: {joined}"
                cleaned_msg = _strip_google_help_urls(msg)
                if retry_delay and retry_delay not in cleaned_msg:
                    cleaned_msg = f"{cleaned_msg}; retry={retry_delay}"
                return f"{head}: {cleaned_msg}"[:500]

            cleaned_msg = _strip_google_help_urls(msg)
            if status and cleaned_msg:
                return f"{status}: {cleaned_msg}"[:350]
            if cleaned_msg:
                return cleaned_msg[:350]
            if status:
                return status
    except Exception:
        pass
    return _strip_google_help_urls(re.sub(r"\s+", " ", text))[:350]


def _endpoint_label(url: str) -> str:
    if "aiplatform.googleapis.com" in url:
        return "vertex-express"
    if "generativelanguage.googleapis.com" in url:
        return "ai-studio"
    return "custom"


def _post_gemini_json(model: str, payload: dict[str, Any], timeout: int = 90) -> dict[str, Any]:
    api_key = get_gemini_api_key()
    if not api_key:
        raise RuntimeError("Не задана переменная окружения GEMINI_API_KEY.")

    body = json.dumps(payload).encode("utf-8")
    urls = _build_gemini_endpoint_urls(model)
    endpoint_errors: list[str] = []

    for idx, url in enumerate(urls):
        surface = _endpoint_label(url)
        req = urllib.request.Request(
            url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": api_key,
                "User-Agent": "LifeRideLife-OpenCyclePipeline/1.0",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            err_text = _extract_gemini_error_summary(
                e.read().decode("utf-8", errors="ignore"),
                http_code=e.code,
            )
            endpoint_errors.append(f"{surface} HTTP {e.code}: {err_text}")
            # Если ключ AQ.* привязан к другой поверхности (AI Studio vs Vertex Express),
            # пробуем резервный endpoint при 401/403
            if e.code in (401, 403) and idx + 1 < len(urls):
                continue
            raise RuntimeError(" | ".join(endpoint_errors)) from e
        except Exception as e:
            endpoint_errors.append(f"{surface} network error: {e}")
            raise RuntimeError(" | ".join(endpoint_errors)) from e

    raise RuntimeError(" | ".join(endpoint_errors) or f"Не удалось выполнить запрос ({model}).")


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    """Надёжно извлекает JSON-объект из ответа модели (с учётом markdown-блоков)."""
    text = (raw_text or "").strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL)
    if fence:
        return json.loads(fence.group(1))

    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        return json.loads(text[start : end + 1])

    raise ValueError(f"Не удалось найти JSON в ответе Gemini: {text[:200]}")


def _prepare_jpeg_for_api(image_bytes: bytes, max_side: int = 1600) -> bytes:
    with Image.open(io.BytesIO(image_bytes)) as img:
        if img.mode != "RGB":
            img = img.convert("RGB")
        img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=90, optimize=True)
        return buf.getvalue()


def _build_analysis_prompt(source_text: str, use_google_search: bool = False) -> str:
    geo_instruction = (
        "Используй Google Search grounding, чтобы сверить точную геометрию "
        "(ETT / Effective Top Tube в см, рекомендуемый рост райдера в см) и реальный вес для указанной модели, года и размера рамы."
        if use_google_search
        else "Определи точную геометрию (ETT / Effective Top Tube в см, рекомендуемый рост райдера в см) "
        "и реальный вес по заводской таблице геометрии для указанной модели, года и размера рамы."
    )
    return (
        "Ты — велоэксперт и редактор каталога Life Ride Life.\n"
        f"Проанализируй текст и фото пересланного поста о велосипеде. {geo_instruction}\n\n"
        "Верни ТОЛЬКО валидный JSON-объект без лишних пояснений со следующими полями:\n"
        "{\n"
        '  "bike_type_title": "Карбоновый шоссер / Карбоновый эндуранс / Карбоновый гравел / Аэрошоссер / Алюминиевый гравел и т.п.",\n'
        '  "headline": "Короткий заголовок формата: <Тип + Бренд на рост X–Y см> (без слова продан)",\n'
        '  "brand": "Бренд латиницей (например Specialized, Canyon, Giant, Pinarello, Scott, Trek, Merida)",\n'
        '  "model": "Точное название модели без бренда (например Tarmac SL7 Comp, Ultimate CF SL 8)",\n'
        '  "year": "Год выпуска 4 цифры или пустая строка если неизвестен",\n'
        '  "country_flag": "Эмодзи-флаг страны бренда (например 🇺🇸, 🇩🇪, 🇮🇹, 🇹🇼, 🇨🇭)",\n'
        '  "availability_status": "in_stock | on_order | buyout (строго по исходному посту!)",\n'
        '  "supplier_price_rub": 185000,\n'
        '  "frame_size": "Размер рамы (например 54, M, M/L, 56)",\n'
        '  "ett_cm": "54,5",\n'
        '  "height_min": 173,\n'
        '  "height_max": 181,\n'
        '  "weight_kg": "8,1",\n'
        '  "condition_label": "новое / отличное / очень хорошее / хорошее",\n'
        '  "stars_frame": 5,\n'
        '  "stars_drivetrain": 5,\n'
        '  "stars_wheels": 5,\n'
        '  "spec_frameset": "Кратко фреймсет (до 70 символов, без точки в конце)",\n'
        '  "spec_groupset": "Кратко группа и тормоза (до 70 символов, без точки в конце)",\n'
        '  "spec_wheels": "Кратко колёса (до 70 символов, без точки в конце)",\n'
        '  "info_summary": "1–2 ёмких предложения о байке на русском (до 180 символов, без слов отзыв/гайд, без хэштегов)",\n'
        '  "bike_classes": ["шоссер", "эндуранс"],\n'
        '  "is_electronic": false\n'
        "}\n\n"
        "Важные правила:\n"
        "- supplier_price_rub — цена ИСХОДНОГО поста в рублях (целое число, БЕЗ добавления 15 000 — наценку прибавит код).\n"
        "- bike_classes — только из списка: гравел, гоночныйэндуранс, эндуранс, шоссер, кроссач, аэрошоссер.\n"
        "- Пиши компактно, чтобы вся итоговая карточка уверенно укладывалась до 1000 символов.\n\n"
        f"ИСХОДНЫЙ ПОСТ:\n{source_text or '(текст отсутствует, определи по фото)'}"
    )


def _is_quota_or_tool_error(exc: Exception) -> bool:
    msg = str(exc)
    return any(
        marker in msg
        for marker in ("HTTP 429", "RESOURCE_EXHAUSTED", "googleSearch", "google_search", "tools")
    )


def analyze_post_with_gemini(
    source_text: str,
    photo_bytes: bytes | None = None,
) -> dict[str, Any]:
    """Анализирует пост через Gemini API (без googleSearch по умолчанию; при включении — fallback без tools на 429)."""
    use_search = is_google_search_enabled()
    image_part: dict[str, Any] | None = None
    if photo_bytes:
        prepared = _prepare_jpeg_for_api(photo_bytes, max_side=1280)
        image_part = {
            "inlineData": {
                "mimeType": "image/jpeg",
                "data": base64.b64encode(prepared).decode("ascii"),
            }
        }

    def _make_payload(with_search: bool) -> dict[str, Any]:
        parts: list[dict[str, Any]] = [
            {"text": _build_analysis_prompt(source_text, use_google_search=with_search)}
        ]
        if image_part is not None:
            parts.append(image_part)
        body: dict[str, Any] = {"contents": [{"role": "user", "parts": parts}]}
        if with_search:
            body["tools"] = [{"googleSearch": {}}]
        return body

    payload_no_tools = _make_payload(with_search=False)
    payload_with_search = _make_payload(with_search=True) if use_search else None

    models = _get_text_models()
    attempt_errors: list[str] = []
    response_json: dict[str, Any] | None = None
    attempt_num = 0

    for model in models:
        if payload_with_search is not None:
            attempt_num += 1
            try:
                response_json = _post_gemini_json(model, payload_with_search, timeout=90)
                break
            except Exception as e:
                logger.warning("Gemini text model %s (googleSearch) failed: %s", model, e)
                attempt_errors.append(f"{attempt_num}) {model} [googleSearch]: {e}")
                if not _is_quota_or_tool_error(e):
                    continue

        attempt_num += 1
        try:
            response_json = _post_gemini_json(model, payload_no_tools, timeout=90)
            break
        except Exception as e:
            logger.warning("Gemini text model %s failed: %s", model, e)
            attempt_errors.append(f"{attempt_num}) {model}: {e}")

    if response_json is None:
        details = "\n".join(attempt_errors) if attempt_errors else "неизвестная ошибка"
        raise RuntimeError(f"Не удалось выполнить анализ через Gemini:\n{details}")

    candidates = response_json.get("candidates") or []
    text_chunks: list[str] = []
    if candidates:
        for part in candidates[0].get("content", {}).get("parts", []):
            if part.get("thought"):
                continue
            if "text" in part:
                text_chunks.append(part["text"])

    raw_output = "\n".join(text_chunks).strip()
    parsed = _extract_json_object(raw_output)

    # Детерминированная сверка цены поставщика (+ строго +15 000 р.)
    regex_price = extract_supplier_price_rub(source_text)
    llm_price_raw = parsed.get("supplier_price_rub")
    llm_price: int | None = None
    if llm_price_raw is not None:
        digits = re.sub(r"[^\d]", "", str(llm_price_raw))
        if digits:
            val = int(digits)
            if 20_000 <= val <= 5_000_000:
                llm_price = val

    supplier_price = regex_price if regex_price is not None else llm_price
    parsed["supplier_price_rub"] = supplier_price
    parsed["final_price_rub"] = apply_markup(supplier_price) if supplier_price else None

    # Детерминированная сверка статуса наличия
    avail_label, avail_tag = detect_availability_status(
        source_text, parsed.get("availability_status")
    )
    parsed["availability_label"] = avail_label
    parsed["availability_tag"] = avail_tag

    return parsed


# --- Генерация студийного фото (Gemini Image API + Pillow watermark) ---


STUDIO_PHOTO_PROMPT = (
    "Edit this photograph of a bicycle into a clean, ultra-sharp commercial studio product shot. "
    "Place the EXACT bicycle from the input image onto a seamless dark matte graphite studio background "
    "and matte floor (hex color #0E1012). "
    "Use soft diffused overhead and side studio lighting with a subtle rim highlight along the frame tubes, "
    "and cast a realistic soft contact shadow under both tires on the dark matte studio floor. "
    "STRICTLY preserve every single detail of the original bicycle: exact frame geometry, proportions, "
    "paint color and finish, all decals and brand lettering on the frame and wheel rims, drivetrain, "
    "crankset, derailleurs, brake calipers, rotors, saddle, handlebars, bar tape, stem, cables, "
    "spokes, wheel profile, and tires with zero distortion or invented parts. "
    "Completely remove the original background, hands, stands, walls, furniture, outdoor clutter, "
    "and any existing watermarks. "
    "Center the full bicycle cleanly in side profile with balanced breathing room around both wheels. "
    "CRITICAL: Do NOT generate or add any text, letters, logos, badges, borders, or watermarks anywhere in the image."
)


def apply_logo_watermark(
    image_bytes: bytes,
    logo_path: str | Path = DEFAULT_LOGO_PATH,
    width_ratio: float = 0.13,
    margin_ratio: float = 0.03,
    opacity: float = 0.42,
) -> bytes:
    """Накладывает прозрачный логотип logo_lrl.png в правый нижний угол фото."""
    with Image.open(io.BytesIO(image_bytes)) as base_img:
        base = base_img.convert("RGBA")

    logo_file = Path(logo_path)
    if not logo_file.exists():
        logger.warning("Логотип не найден по пути %s — возвращаю фото без наложения", logo_file)
        out_buf = io.BytesIO()
        base.convert("RGB").save(out_buf, format="JPEG", quality=92, optimize=True)
        return out_buf.getvalue()

    with Image.open(logo_file) as logo_img:
        logo = logo_img.convert("RGBA")

    bw, bh = base.size
    target_w = max(24, int(round(bw * width_ratio)))
    aspect = logo.height / max(1, logo.width)
    target_h = max(16, int(round(target_w * aspect)))
    logo_resized = logo.resize((target_w, target_h), Image.Resampling.LANCZOS)

    # Применяем прозрачность (по умолчанию 42%, диапазон 40–45%)
    r, g, b, a = logo_resized.split()
    a = a.point(lambda px: int(round(px * opacity)))
    logo_faded = Image.merge("RGBA", (r, g, b, a))

    margin_x = max(8, int(round(bw * margin_ratio)))
    margin_y = max(8, int(round(bh * margin_ratio)))
    pos_x = max(0, bw - target_w - margin_x)
    pos_y = max(0, bh - target_h - margin_y)

    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    overlay.paste(logo_faded, (pos_x, pos_y), logo_faded)
    composited = Image.alpha_composite(base, overlay).convert("RGB")

    out_buf = io.BytesIO()
    composited.save(out_buf, format="JPEG", quality=92, subsampling=0, optimize=True)
    return out_buf.getvalue()


def generate_studio_photo_raw(source_image_bytes: bytes) -> bytes:
    """Генерирует студийное фото велосипеда (Image-to-Image) через Gemini Image API."""
    prepared = _prepare_jpeg_for_api(source_image_bytes, max_side=1600)
    payload: dict[str, Any] = {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {
                        "inlineData": {
                            "mimeType": "image/jpeg",
                            "data": base64.b64encode(prepared).decode("ascii"),
                        }
                    },
                    {"text": STUDIO_PHOTO_PROMPT},
                ],
            }
        ],
        "generationConfig": {
            "responseModalities": ["IMAGE", "TEXT"],
        },
    }

    models = _get_image_models()
    attempt_errors: list[str] = []
    for idx, model in enumerate(models, start=1):
        try:
            resp = _post_gemini_json(model, payload, timeout=120)
            for cand in resp.get("candidates", []):
                for part in cand.get("content", {}).get("parts", []):
                    inline = part.get("inlineData") or part.get("inline_data")
                    if inline and inline.get("data"):
                        mime = inline.get("mimeType") or inline.get("mime_type") or ""
                        if not mime or mime.startswith("image/"):
                            return base64.b64decode(inline["data"])
            attempt_errors.append(f"{idx}) {model}: модель не вернула изображение в ответе")
        except Exception as e:
            logger.warning("Gemini image model %s failed: %s", model, e)
            attempt_errors.append(f"{idx}) {model}: {e}")

    details = "\n".join(attempt_errors) if attempt_errors else "неизвестная ошибка"
    raise RuntimeError(f"Не удалось сгенерировать студийное фото через Gemini:\n{details}")


def generate_studio_photo(
    source_image_bytes: bytes,
    logo_path: str | Path = DEFAULT_LOGO_PATH,
) -> bytes:
    """Полный цикл: Image-to-Image студия #0E1012 + наложение логотипа Pillow."""
    raw_studio = generate_studio_photo_raw(source_image_bytes)
    return apply_logo_watermark(raw_studio, logo_path=logo_path)


def generate_studio_photo_with_fallback(
    source_image_bytes: bytes,
    logo_path: str | Path = DEFAULT_LOGO_PATH,
) -> tuple[bytes, str | None]:
    """Генерирует студийное фото с логотипом; при 429 или любой ошибке ИИ накладывает logo_lrl.png на исходник."""
    try:
        raw_studio = generate_studio_photo_raw(source_image_bytes)
        return apply_logo_watermark(raw_studio, logo_path=logo_path), None
    except Exception as e:
        logger.warning(
            "Gemini Image API не ответил (%s) — накладываю logo_lrl.png на исходное фото",
            e,
        )
        fallback_bytes = apply_logo_watermark(source_image_bytes, logo_path=logo_path)
        return fallback_bytes, str(e)


# --- Асинхронная обёртка всего конвейера ---


async def generate_studio_photo_async(
    source_image_bytes: bytes,
    logo_path: str | Path = DEFAULT_LOGO_PATH,
) -> bytes:
    return await asyncio.to_thread(generate_studio_photo, source_image_bytes, logo_path)


async def prepare_opencycle_post(
    source_text: str,
    source_image_bytes: bytes,
    logo_path: str | Path = DEFAULT_LOGO_PATH,
) -> PreparedBikePost:
    """Анализирует пост и готовит фото (при сбое/429 ИИ-фото не роняет карточку, а берёт исходник + logo_lrl.png)."""
    # Сначала текст, чтобы на Free tier генерация фото не съедала RPM-квоту текстового запроса
    parsed_result = await asyncio.to_thread(
        analyze_post_with_gemini, source_text, source_image_bytes
    )
    caption = format_post_caption(parsed_result, source_text=source_text)

    studio_bytes, image_warning = await asyncio.to_thread(
        generate_studio_photo_with_fallback, source_image_bytes, logo_path
    )

    return PreparedBikePost(
        caption=caption,
        studio_photo_bytes=studio_bytes,
        parsed_data=parsed_result,
        image_warning=image_warning,
        used_fallback_photo=bool(image_warning),
    )


# --- Триггер обновления Mini App (GitHub Actions workflow_dispatch) ---


def trigger_catalog_update_workflow(ref: str = "main") -> tuple[bool, str]:
    """Запускает .github/workflows/update.yml через GitHub REST API (workflow_dispatch)."""
    token = os.getenv("GITHUB_TOKEN", "").strip()
    if not token:
        return False, "Не задана переменная GITHUB_TOKEN — обновление Mini App не запущено."

    api_url = (
        f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}"
        f"/actions/workflows/{GITHUB_WORKFLOW_FILE}/dispatches"
    )
    payload = json.dumps({"ref": ref}).encode("utf-8")
    req = urllib.request.Request(
        api_url,
        data=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "LifeRideLife-Helper",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            if resp.status in (200, 201, 204):
                return True, "Обновление каталога Mini App запущено в GitHub Actions."
            return False, f"GitHub Actions вернул неожиданный статус: {resp.status}"
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore")
        return False, f"Ошибка запуска GitHub Actions ({e.code}): {err_body[:180]}"
    except Exception as e:
        return False, f"Сетевая ошибка при запуске GitHub Actions: {e}"
