"""Автоматический конвейер подготовки карточек велосипедов (OpenCycle -> Life Ride Life).

Возможности:
1. Анализ пересланного поста через Gemini API (с определением геометрии, ETT,
   модельного года/поколения и подробным описанием фреймсета).
2. Строгий расчёт цены (+15 000 р. к цене поставщика), корректировка нижней границы
   рекомендованного роста (+2–3 см), определение статуса наличия, валидация и
   генерация хэштегов под фильтры Mini App (export_posts.py).
3. Форматирование карточки под Telegram HTML (parse_mode="HTML") с выравниванием
   звёзд состояния и кликабельными ссылками в подвале.
4. Запуск GitHub Actions workflow (update.yml) для автообновления products.json.
"""

from __future__ import annotations

import asyncio
import base64
import html
import io
import json
import logging
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from PIL import Image

logger = logging.getLogger(__name__)

# --- Константы проекта ---

PRICE_MARKUP_RUB = 15_000
HEIGHT_MIN_OFFSET_CM = 3
MAX_CAPTION_LENGTH = 1000
TELEGRAM_CAPTION_HARD_LIMIT = 1024

FOOTER_LINKS_PLAIN = "Помощник // Кемпы Abhaz Band"
FOOTER_LINKS_HTML = (
    '<a href="https://t.me/liferidelife_ai">Помощник</a> // '
    '<a href="https://t.me/AbhazBand_bot">Кемпы Abhaz Band</a>'
)

DEFAULT_TEXT_MODELS = (
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
)

GITHUB_OWNER = os.getenv("GITHUB_OWNER", "jora71441-design")
GITHUB_REPO = os.getenv("GITHUB_REPO", "LifeRideLife")
GITHUB_WORKFLOW_FILE = os.getenv("GITHUB_WORKFLOW_FILE", "update.yml")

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

# Синхронизированные с Mini App (index.html, quiz.js) классы велосипедов
# Порядок задаёт приоритет при определении основного bike_type (от наиболее специфичного к общему)
CANONICAL_BIKE_TYPES: tuple[str, ...] = (
    "туринг",
    "гравел",
    "кроссач",
    "аэрошоссер",
    "гоночныйэндуранс",
    "эндуранс",
    "шоссер",
)

# Канонические хэштеги классов байка
ALLOWED_CLASS_TAGS: dict[str, str] = {
    "туринг": "#туринг",
    "туринговый": "#туринг",
    "touring": "#туринг",
    "байкпакинг": "#туринг",
    "bikepacking": "#туринг",
    "экспедиционный": "#туринг",
    "рандоннер": "#туринг",
    "гравел": "#гравел",
    "грэвел": "#гравел",
    "гравийник": "#гравел",
    "гравийный": "#гравел",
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
    photo_bytes: bytes
    parsed_data: dict[str, Any]
    metadata: dict[str, Any] | None = None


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


ELECTRONIC_DRIVETRAIN_RE = re.compile(
    r"(?:#электро|\b(?:di2|axs|etap|eps|wheeltop|eds|l-?twoo\s*e(?:rx|gr)|erx|egr|электро(?:нн\w*)?|electronic)\b)",
    re.IGNORECASE,
)

NON_CARBON_FRAME_RE = re.compile(
    r"\b(?:алюмин\w*|аллюмин\w*|alloy|alumin\w*|aluxx|smartform|caad|хромол\w*|cr-?mo|chromoly|сталь\w*|steel|титан\w*|titanium)\b",
    re.IGNORECASE,
)

CARBON_FRAME_RE = re.compile(
    r"\b(?:карбон\w*|carbon|composite|oclv|fact\s*\d+r?|toray\w*|t700|t800|t1000|t1100|hmf|hmx|cf\s*slx?|cfr|slr\s*carbon)\b",
    re.IGNORECASE,
)

TOURING_HINTS_RE = re.compile(
    r"\b(?:туринг\w*|touring|байкпакинг\w*|bikepack\w*|экспедицион\w*|рандонн\w*|randonneur|disc\s*trucker|long\s*haul\s*trucker|kona\s*sutra|hobootleg|bridge\s*club|awol|520\s*grando|four\s*corners|marathon\s*tour)\b",
    re.IGNORECASE,
)


def detect_is_electronic(
    groupset_text: str | None = "",
    source_text: str = "",
    llm_is_electronic: Any = None,
) -> bool:
    """Определяет наличие электронной трансмиссии (Di2 / AXS / EPS / WheelTop / L-TWOO eRX)."""
    if isinstance(llm_is_electronic, bool) and llm_is_electronic:
        return True
    combined = f"{groupset_text or ''} {source_text or ''}"
    return bool(ELECTRONIC_DRIVETRAIN_RE.search(combined))


def detect_is_carbon(
    spec_frameset: str | None = "",
    bike_type_title: str | None = "",
    headline: str | None = "",
    llm_is_carbon: Any = None,
) -> bool:
    """Определяет, карбоновая ли рама/фреймсет (не путая алюминиевую раму с карбоновой вилкой)."""
    frame_text = f"{bike_type_title or ''} {headline or ''} {spec_frameset or ''}".strip()
    if frame_text:
        # Убираем упоминания карбоновой вилки, чтобы не засчитать алюминиевый/стальной фреймсет за карбон
        without_carbon_fork = re.sub(
            r"карбонов\w*\s+вилк\w*|carbon\s+fork",
            " ",
            frame_text,
            flags=re.IGNORECASE,
        )
        if NON_CARBON_FRAME_RE.search(without_carbon_fork):
            return False
        if CARBON_FRAME_RE.search(without_carbon_fork):
            return True
    if isinstance(llm_is_carbon, bool):
        return llm_is_carbon
    if isinstance(llm_is_carbon, str) and llm_is_carbon.strip().lower() in ("true", "false"):
        return llm_is_carbon.strip().lower() == "true"
    return False


def resolve_bike_type(
    bike_type: str | None = None,
    bike_classes: list[str] | str | None = None,
    bike_type_title: str | None = None,
    model: str | None = None,
    spec_frameset: str | None = None,
    source_text: str = "",
) -> str:
    """Синхронизирует класс байка с Mini App (туринг, гравел, кроссач, аэрошоссер, гоночныйэндуранс, эндуранс, шоссер).

    Чётко различает туринги/байкпакинг ('туринг') и гравийники ('гравел').
    """
    candidates: list[str] = []

    def _collect(raw_val: Any) -> None:
        if not raw_val:
            return
        items = [raw_val] if isinstance(raw_val, str) else list(raw_val)
        for item in items:
            clean = str(item or "").strip().lower().lstrip("#")
            if not clean:
                continue
            mapped = ALLOWED_CLASS_TAGS.get(clean)
            if not mapped:
                for k, v in ALLOWED_CLASS_TAGS.items():
                    if k in clean:
                        mapped = v
                        break
            if mapped:
                canonical = mapped.lstrip("#")
                if canonical not in candidates:
                    candidates.append(canonical)

    # 1. Явные туринг/байкпакинг маркеры в модели, заголовке или исходном посте
    combined_hint = f"{bike_type or ''} {bike_type_title or ''} {model or ''} {spec_frameset or ''} {source_text or ''}"
    if TOURING_HINTS_RE.search(combined_hint):
        candidates.append("туринг")

    _collect(bike_type)
    _collect(bike_classes)
    _collect(bike_type_title)

    # Возвращаем наиболее специфичный класс по каноническому приоритету
    for canonical in CANONICAL_BIKE_TYPES:
        if canonical in candidates:
            return canonical

    return "шоссер"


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

    if detect_is_electronic(groupset_text, source_text, is_electronic):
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


def adjust_rider_height_range(
    height_min: Any,
    height_max: Any,
    already_adjusted: bool = False,
) -> tuple[int | None, int | None]:
    """Прибавляет +3 см (или +2 см для узкого диапазона) к минимальной границе роста.

    Например, для Giant M (171–181 см по таблице производителя) вернёт (174, 181).
    """
    def _to_int(val: Any) -> int | None:
        if val is None or val == "":
            return None
        m = re.search(r"\d{3}", str(val))
        return int(m.group(0)) if m else None

    lo = _to_int(height_min)
    hi = _to_int(height_max)
    if lo is not None and hi is not None and lo > hi:
        lo, hi = hi, lo
    if already_adjusted or lo is None:
        return lo, hi

    if hi is not None:
        span = hi - lo
        if span >= 6:
            lo += HEIGHT_MIN_OFFSET_CM  # +3 см (например 171–181 -> 174–181)
        elif span >= 4:
            lo += 2
        elif span >= 3:
            lo += 2
    else:
        lo += HEIGHT_MIN_OFFSET_CM
    return lo, hi


def _extract_year_from_text(text: str) -> str:
    if not text:
        return ""
    m = re.search(r"\b(201[5-9]|202[0-7])\b", text)
    return m.group(1) if m else ""


def format_model_with_year(
    brand: str,
    model_name: str,
    year: str = "",
    generation: str = "",
    source_text: str = "",
) -> str:
    """Формирует название модели с годом и поколением (например 'Giant Propel Advanced (2023)' или 'BMC Teammachine SLR (Gen 4, 2021)')."""
    brand_clean = brand.strip()
    model_clean = model_name.strip()
    if brand_clean and model_clean and not model_clean.lower().startswith(brand_clean.lower()):
        full_model = f"{brand_clean} {model_clean}"
    else:
        full_model = model_clean or brand_clean or "Уточняется"

    # Определяем 4-значный год (с fallback на исходный текст поста)
    year_match = re.search(r"\b(20\d{2})\b", str(year or ""))
    year_clean = year_match.group(1) if year_match else _extract_year_from_text(source_text)

    gen_clean = re.sub(r"[()]", "", str(generation or "")).strip()
    if gen_clean and gen_clean.lower() in full_model.lower():
        gen_clean = ""

    # Если год уже присутствует в названии модели (например в скобках), не дублируем его
    if year_clean and year_clean in full_model:
        year_clean = ""

    meta_parts: list[str] = []
    if gen_clean:
        meta_parts.append(gen_clean)
    if year_clean:
        meta_parts.append(year_clean)

    if meta_parts:
        return f"{full_model} ({', '.join(meta_parts)})"
    return full_model


def rendered_caption_length(html_caption: str) -> int:
    """Возвращает длину видимого текста (без HTML-тегов), которую проверяет Telegram (лимит 1024)."""
    without_tags = re.sub(r"<[^>]+>", "", html_caption)
    return len(html.unescape(without_tags))


def wrap_hashtag_footer_spoiler(escaped_html: str) -> str:
    """Оборачивает нижний блок строк с хэштегами (#... / @LifeRideLife) в <tg-spoiler>...</tg-spoiler>.

    Вызывается ПОСЛЕ html.escape, чтобы HTML-теги не были экранированы.
    """
    if not escaped_html or "<tg-spoiler>" in escaped_html:
        return escaped_html

    lines = escaped_html.splitlines()
    end_idx = len(lines)
    while end_idx > 0 and not lines[end_idx - 1].strip():
        end_idx -= 1
    if end_idx == 0:
        return escaped_html

    start_idx = end_idx
    while start_idx > 0:
        line = lines[start_idx - 1].strip()
        if not line:
            break
        if line.startswith("#") or ("#" in line and "@LifeRideLife" in line):
            start_idx -= 1
        else:
            break

    if start_idx == end_idx:
        return escaped_html

    footer_block = "\n".join(lines[start_idx:end_idx])
    wrapped_lines = lines[:start_idx] + [f"<tg-spoiler>{footer_block}</tg-spoiler>"] + lines[end_idx:]
    return "\n".join(wrapped_lines)


def prepare_edited_caption_html(raw_text: str) -> str:
    """Готовит вручную отредактированный админом текст под parse_mode='HTML'.

    Если админ прислал обычный текст (без HTML-ссылок), безопасно экранирует спецсимволы,
    восстанавливает кликабельные ссылки в подвале и оборачивает хэштеги в <tg-spoiler>.
    """
    text = (raw_text or "").strip()
    if "<a " in text and "</a>" in text:
        return wrap_hashtag_footer_spoiler(text)
    escaped = html.escape(text, quote=False)
    if FOOTER_LINKS_PLAIN in escaped:
        escaped = escaped.replace(FOOTER_LINKS_PLAIN, FOOTER_LINKS_HTML, 1)
    return wrap_hashtag_footer_spoiler(escaped)


def extract_bike_metadata(data: dict[str, Any], source_text: str = "") -> dict[str, Any]:
    """Формирует структурированные метаданные байка для черновика и таблицы lrl_scheduled_posts."""
    final_price_rub = data.get("final_price_rub")
    if final_price_rub is None:
        supplier = data.get("supplier_price_rub") or extract_supplier_price_rub(source_text)
        final_price_rub = apply_markup(supplier) if supplier else None

    if data.get("height_adjusted") and data.get("height_min") is not None:
        height_min, height_max = adjust_rider_height_range(
            data.get("height_min"),
            data.get("height_max"),
            already_adjusted=True,
        )
    else:
        raw_h_min = (
            data.get("manufacturer_height_min")
            if data.get("manufacturer_height_min") is not None
            else data.get("height_min")
        )
        raw_h_max = (
            data.get("manufacturer_height_max")
            if data.get("manufacturer_height_max") is not None
            else data.get("height_max")
        )
        height_min, height_max = adjust_rider_height_range(
            raw_h_min,
            raw_h_max,
            already_adjusted=False,
        )

    spec_frameset = str(data.get("spec_frameset") or "")
    spec_groupset = str(data.get("spec_groupset") or "")
    bike_type_title = str(data.get("bike_type_title") or "")
    headline = str(data.get("headline") or "")

    bike_type = resolve_bike_type(
        bike_type=data.get("bike_type"),
        bike_classes=data.get("bike_classes"),
        bike_type_title=bike_type_title,
        model=str(data.get("model") or ""),
        spec_frameset=spec_frameset,
        source_text=source_text,
    )
    is_electronic = detect_is_electronic(
        groupset_text=spec_groupset,
        source_text=source_text,
        llm_is_electronic=data.get("is_electronic"),
    )
    is_carbon = detect_is_carbon(
        spec_frameset=spec_frameset,
        bike_type_title=bike_type_title,
        headline=headline,
        llm_is_carbon=data.get("is_carbon"),
    )

    return {
        "height_min": int(height_min) if height_min is not None else None,
        "height_max": int(height_max) if height_max is not None else None,
        "price_rub": int(final_price_rub) if final_price_rub is not None else None,
        "bike_type": bike_type,
        "is_electronic": bool(is_electronic),
        "is_carbon": bool(is_carbon),
    }


def sync_metadata_from_caption(
    metadata: dict[str, Any] | None,
    caption_html: str,
) -> dict[str, Any]:
    """Актуализирует price_rub, рост, класс и флаги метаданных после ручной правки текста/цены."""
    updated = dict(metadata or {})
    plain = html.unescape(re.sub(r"<[^>]+>", "", caption_html or ""))

    # 1. Цена из строки '💰 Цена: ... р.' (или общего парсера цены)
    price_line = re.search(
        r"💰\s*Цена:\s*(\d{1,3}(?:[\s\u00a0\.]\d{3})+|\d{5,7})",
        plain,
        flags=re.IGNORECASE,
    )
    if price_line:
        digits = re.sub(r"[^\d]", "", price_line.group(1))
        if digits:
            updated["price_rub"] = int(digits)
    else:
        parsed_price = extract_supplier_price_rub(plain)
        if parsed_price is not None:
            updated["price_rub"] = parsed_price

    # 2. Рост из строки '🧍 На рост: X–Y± см' или заголовка 'на рост X–Y см'
    height_match = re.search(
        r"(?:🧍\s*На\s+рост:|на\s+рост)\s*(\d{3})\s*[-–—]\s*(\d{3})",
        plain,
        flags=re.IGNORECASE,
    )
    if height_match:
        h_min, h_max = int(height_match.group(1)), int(height_match.group(2))
        if h_min > h_max:
            h_min, h_max = h_max, h_min
        updated["height_min"] = h_min
        updated["height_max"] = h_max

    # 3. Класс байка по хэштегам в обновлённом тексте (если присутствуют канонические теги)
    found_tags = re.findall(r"#[a-zA-Z0-9_а-яА-ЯёЁ]+", plain)
    class_tags_in_caption = [
        t for t in found_tags if t.lower().lstrip("#") in ALLOWED_CLASS_TAGS
    ]
    if class_tags_in_caption:
        updated["bike_type"] = resolve_bike_type(bike_classes=class_tags_in_caption)

    # 4. Электронная трансмиссия по строке группы или тегу #электро
    group_match = re.search(r"[–—-]\s*группа:\s*([^\n;]+)", plain, flags=re.IGNORECASE)
    if group_match or "#электро" in plain.lower():
        group_str = group_match.group(1) if group_match else ""
        updated["is_electronic"] = detect_is_electronic(
            groupset_text=group_str,
            source_text="#электро" if "#электро" in plain.lower() else "",
        )

    # 5. Карбоновый фреймсет по строке фреймсета и заголовку
    first_line = next((ln.strip() for ln in plain.splitlines() if ln.strip()), "")
    frame_match = re.search(r"[–—-]\s*фреймсет:\s*([^\n;]+)", plain, flags=re.IGNORECASE)
    if frame_match or first_line:
        updated["is_carbon"] = detect_is_carbon(
            spec_frameset=frame_match.group(1) if frame_match else "",
            headline=first_line,
            llm_is_carbon=updated.get("is_carbon"),
        )

    return updated


def format_post_caption(data: dict[str, Any], source_text: str = "") -> str:
    """Формирует HTML-текст поста (parse_mode='HTML') с видимой длиной <= 1000 символов."""
    availability_label, availability_tag = detect_availability_status(
        source_text, data.get("availability_status")
    )

    final_price_rub = data.get("final_price_rub")
    if final_price_rub is None:
        supplier = data.get("supplier_price_rub") or extract_supplier_price_rub(source_text)
        final_price_rub = apply_markup(supplier) if supplier else None

    price_str = format_rub_price(final_price_rub) if final_price_rub else "по запросу"

    if data.get("height_adjusted") and data.get("height_min") is not None:
        height_min, height_max = adjust_rider_height_range(
            data.get("height_min"),
            data.get("height_max"),
            already_adjusted=True,
        )
    else:
        raw_h_min = (
            data.get("manufacturer_height_min")
            if data.get("manufacturer_height_min") is not None
            else data.get("height_min")
        )
        raw_h_max = (
            data.get("manufacturer_height_max")
            if data.get("manufacturer_height_max") is not None
            else data.get("height_max")
        )
        height_min, height_max = adjust_rider_height_range(
            raw_h_min,
            raw_h_max,
            already_adjusted=False,
        )
    if height_min and height_max:
        height_range_str = f"{height_min}–{height_max}"
    elif height_min:
        height_range_str = f"{height_min}"
    elif height_max:
        height_range_str = f"{height_max}"
    else:
        height_range_str = "уточняйте"

    brand = (data.get("brand") or "").strip()
    model_name = (data.get("model") or "").strip()
    year = str(data.get("year") or "").strip()
    generation = str(data.get("generation") or "").strip()
    bike_type_title = (data.get("bike_type_title") or "Шоссейный велосипед").strip()

    # Заголовок: <Тип + Бренд на рост X–Y см> (всегда синхронизирован с скорректированным ростом)
    headline = (data.get("headline") or "").strip()
    if headline and height_range_str != "уточняйте":
        if re.search(r"\d{3}\s*[-–—]\s*\d{3}\s*см", headline, flags=re.IGNORECASE):
            headline = re.sub(
                r"\d{3}\s*[-–—]\s*\d{3}\s*см",
                f"{height_range_str} см",
                headline,
                count=1,
                flags=re.IGNORECASE,
            )
        elif "на рост" not in headline.lower():
            headline = f"{headline} на рост {height_range_str} см"
    if not headline:
        brand_part = f" {brand}" if brand and brand.lower() not in bike_type_title.lower() else ""
        if height_range_str != "уточняйте":
            headline = f"{bike_type_title}{brand_part} на рост {height_range_str} см"
        else:
            headline = f"{bike_type_title}{brand_part}".strip()
    headline = re.sub(r"\bпродан[аоы]?\b", "", headline, flags=re.IGNORECASE).strip()
    headline = re.sub(r"\s+", " ", headline)

    # Модель + (Поколение, Год) + Флаг
    full_model = format_model_with_year(
        brand=brand,
        model_name=model_name,
        year=year,
        generation=generation,
        source_text=source_text,
    )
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

    # Состояние и звёзды (выровнены в один вертикальный столбец через \u2002 / \u00A0)
    condition_label = (data.get("condition_label") or "отличное").strip().lower()
    stars_frame = _format_stars(data.get("stars_frame", 5))
    stars_drivetrain = _format_stars(data.get("stars_drivetrain", 5))
    stars_wheels = _format_stars(data.get("stars_wheels", 5))

    # Комплектация (фреймсет подробнее, без дублирования с инфоблоком)
    spec_frameset = _sanitize_for_catalog_parser(
        (data.get("spec_frameset") or "карбоновый фреймсет").rstrip(".; ")
    )
    spec_groupset = _sanitize_for_catalog_parser(
        (data.get("spec_groupset") or "уточняется").rstrip(".; ")
    )
    spec_wheels = _sanitize_for_catalog_parser(
        (data.get("spec_wheels") or "уточняется").rstrip(".; ")
    )

    # Описание ℹ️: профиль задач и сценарий использования (без повторения навески)
    info_text = _sanitize_for_catalog_parser(
        (data.get("info_summary") or "Сбалансированный байк для тренировок, объёмных выездов и быстрых стартов.").strip()
    ).rstrip(".🏁 ")

    # Хэштеги (учитываем и resolved bike_type, чтобы #туринг/#гравел не терялись)
    resolved_type = resolve_bike_type(
        bike_type=data.get("bike_type"),
        bike_classes=data.get("bike_classes"),
        bike_type_title=data.get("bike_type_title"),
        model=model_name,
        spec_frameset=spec_frameset,
        source_text=source_text,
    )
    raw_classes = data.get("bike_classes")
    class_list = [raw_classes] if isinstance(raw_classes, str) else list(raw_classes or [])
    if resolved_type and all(resolved_type != str(c).strip().lower().lstrip("#") for c in class_list):
        class_list.insert(0, resolved_type)
    hashtags_line = build_hashtags(
        final_price_rub=final_price_rub,
        availability_tag=availability_tag,
        height_min=height_min,
        height_max=height_max,
        bike_classes=class_list,
        brand=brand,
        groupset_text=spec_groupset,
        source_text=source_text,
        is_electronic=data.get("is_electronic"),
    )

    height_display = f"{height_range_str}± см" if height_range_str != "уточняйте" else "уточняйте"

    esc = lambda s: html.escape(s, quote=False)

    def _assemble(fs: str, gr: str, wh: str, info: str) -> str:
        info_line = (
            f"ℹ️ {esc(info)}. 🏁"
            if info
            else "ℹ️ Отличный вариант для тренировок и стартов. 🏁"
        )
        return (
            f"{esc(headline)}\n\n"
            f"🔥 {esc(availability_label)}. Доставка по всей РФ.\n"
            f"⚪ Модель: {esc(full_model)} {esc(flag)}\n"
            f"🧍 На рост: {esc(height_display)};\n"
            f"📏 Размер рамы: {esc(size_line)};\n"
            f"⚖️ Вес: {esc(weight_str)};\n"
            f"🔧 Состояние ({esc(condition_label)}):\n"
            f"— рама:\u2002\u2002\u00A0\u00A0{stars_frame}\n"
            f"— навеска:\u00A0{stars_drivetrain}\n"
            f"— колёса:\u2002\u00A0{stars_wheels}\n"
            f"💰 Цена: {esc(price_str)} р.\n"
            f"🔗 Детали: фото по запросу\n\n"
            f"🎁 Именной сертификат с плюшками от Abhaz Band и партнёров.\n\n"
            f"⚙️ Комплектация:\n"
            f"– фреймсет: {esc(fs)};\n"
            f"– группа: {esc(gr)};\n"
            f"– колёса: {esc(wh)}.\n\n"
            f"{info_line}\n"
            f"———\n"
            f"🤝 Подбор велов и запчастей: @Piti4\n"
            f"➡️ Реализация ваших коней.\n"
            f"📲 {FOOTER_LINKS_HTML}\n\n"
            f"<tg-spoiler>{esc(hashtags_line)}</tg-spoiler>"
        )

    caption = _assemble(spec_frameset, spec_groupset, spec_wheels, info_text)

    # Шаг 1 сжатия: автоматически сжимаем блок описания ℹ️ до видимого лимита <= 1000
    if rendered_caption_length(caption) > MAX_CAPTION_LENGTH:
        overflow = rendered_caption_length(caption) - MAX_CAPTION_LENGTH
        target_info_len = max(25, len(info_text) - overflow)
        compressed_info = _compress_info_text(info_text, target_info_len)
        caption = _assemble(spec_frameset, spec_groupset, spec_wheels, compressed_info)

    # Шаг 2 сжатия (если комплектация оказалась слишком длинной): мягко подрезаем спеки, сохраняя подробный фреймсет
    if rendered_caption_length(caption) > MAX_CAPTION_LENGTH:
        for fs_cap, other_cap in ((130, 80), (105, 65), (85, 50), (65, 38)):
            fs_s = _truncate_clean(spec_frameset, fs_cap)
            gr_s = _truncate_clean(spec_groupset, other_cap)
            wh_s = _truncate_clean(spec_wheels, other_cap)
            probe = _assemble(fs_s, gr_s, wh_s, "")
            remaining_for_info = MAX_CAPTION_LENGTH - rendered_caption_length(probe)
            if remaining_for_info >= 20:
                info_s = _compress_info_text(info_text, remaining_for_info)
                caption = _assemble(fs_s, gr_s, wh_s, info_s)
                if rendered_caption_length(caption) <= MAX_CAPTION_LENGTH:
                    break
            else:
                caption = _assemble(fs_s, gr_s, wh_s, "")
                if rendered_caption_length(caption) <= MAX_CAPTION_LENGTH:
                    break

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
        "(ETT / Effective Top Tube в см, официальный рекомендованный производителем рост райдера в см), "
        "модельный год/поколение и реальный вес для указанной модели и размера рамы."
        if use_google_search
        else "Определи точную геометрию (ETT / Effective Top Tube в см, официальный рекомендованный производителем рост райдера в см), "
        "модельный год/поколение и реальный вес по заводской таблице геометрии для указанной модели и размера рамы."
    )
    return (
        "Ты — велоэксперт и редактор каталога Life Ride Life.\n"
        f"Проанализируй текст и фото пересланного поста о велосипеде. {geo_instruction}\n\n"
        "Верни ТОЛЬКО валидный JSON-объект без лишних пояснений со следующими полями:\n"
        "{\n"
        '  "bike_type_title": "Карбоновый шоссер / Карбоновый аэрошоссер / Карбоновый эндуранс / Карбоновый гравел / Алюминиевый гравел и т.п.",\n'
        '  "headline": "Короткий заголовок формата: <Тип + Бренд на рост X–Y см> (без слова продан)",\n'
        '  "brand": "Бренд латиницей (например Giant, BMC, Specialized, Canyon, Pinarello, Scott, Trek, Merida)",\n'
        '  "model": "Точное название модели без бренда, без поколения в скобках и без года (например Propel Advanced, Teammachine SLR, Tarmac SL7 Comp)",\n'
        '  "generation": "Поколение, если уместно и его нет в поле model (например Gen 4, Gen 3), иначе пустая строка",\n'
        '  "year": "ОБЯЗАТЕЛЬНО 4-значный модельный год (например 2023 или 2021 — определи по тексту, расцветке рамы и поколению навески на фото)",\n'
        '  "country_flag": "Эмодзи-флаг страны бренда (например 🇺🇸, 🇩🇪, 🇮🇹, 🇹🇼, 🇨🇭)",\n'
        '  "availability_status": "in_stock | on_order | buyout (строго по исходному посту!)",\n'
        '  "supplier_price_rub": 185000,\n'
        '  "frame_size": "Размер рамы (например 54, M, M/L, 56)",\n'
        '  "ett_cm": "54,5",\n'
        '  "manufacturer_height_min": 171,\n'
        '  "manufacturer_height_max": 181,\n'
        '  "weight_kg": "8,1",\n'
        '  "condition_label": "новое / отличное / очень хорошее / хорошее",\n'
        '  "stars_frame": 5,\n'
        '  "stars_drivetrain": 5,\n'
        '  "stars_wheels": 5,\n'
        '  "spec_frameset": "Подробно о фреймсете (до 125 символов, без точки в конце): тип рамы, марка/класс карбона, ключевые технологии, интеграция проводки/кокпита или демпфирование",\n'
        '  "spec_groupset": "Кратко группа, число скоростей и тормоза (до 75 символов, без точки в конце)",\n'
        '  "spec_wheels": "Кратко колёса/обода и покрышки (до 75 символов, без точки в конце)",\n'
        '  "info_summary": "1–2 ёмких предложения о профиле задач, характере байка и сценарии использования (для кого и где раскрывается) строго в тоне реального уровня комплектации по 4 уровням ниже. БЕЗ повторного перечисления деталей из «Комплектации»!",\n'
        '  "bike_type": "Один основной класс строго из списка: туринг | гравел | кроссач | аэрошоссер | гоночныйэндуранс | эндуранс | шоссер (различай туринги/байкпакинг и гравийники)",\n'
        '  "bike_classes": ["шоссер", "аэрошоссер"],\n'
        '  "is_electronic": false,\n'
        '  "is_carbon": true\n'
        "}\n\n"
        "Калибровка тона и эпитетов для блока info_summary (ℹ️) — строго по реальному уровню байка:\n"
        "1. Начальный / базовый (алюминий или бюджетный карбон, трансмиссия Shimano Claris/Sora/Tiagra, SRAM Apex, базовые алюминиевые колёса):\n"
        "   - ЗАПРЕЩЕНО использовать: «легендарный», «культовый», «топовый», «профессиональный», «гоночный болид».\n"
        "   - Тон: честный, практичный, дружелюбный — акцент на надёжность, комфорт, понятный вход в шоссе/гравий, удобную геометрию, потенциал для тренировок и дальнейшего апгрейда.\n"
        "   - Пример: «Сбалансированный карбоновый шоссейник для уверенного старта и регулярных тренировок: предсказуемая управляемость, дисковая гидравлика и отличная база под будущий апгрейд колёс.»\n"
        "2. Средний / любительский (карбон, Shimano 105 / Ultegra механика, SRAM Rival, рабочие алюминиевые или недорогие карбоновые колёса):\n"
        "   - ЗАПРЕЩЕНО использовать: «легендарный», «культовый», «снаряд уровня WorldTour».\n"
        "   - Тон: уверенный, рабочий — акцент на баланс цены и возможностей, ресурс, универсальность для групповых заездов, бреветов, гор и любительских стартов.\n"
        "   - Пример: «Крепкий универсальный шоссейник для активных тренировок, длинных заездов и любительских стартов — отличный баланс жёсткости, веса и надёжности.»\n"
        "3. Предтоп / продвинутый (электроника Ultegra Di2 / Force AXS / Rival AXS в паре с хорошими карбоновыми колёсами, продвинутые линейки брендов):\n"
        "   - Можно использовать: «породистый», «технологичный», «боевой», «проверенный». Слово «легендарный» НЕ использовать без статуса культовой серии.\n"
        "   - Тон: про эффективность, скорость, аэродинамику/лёгкость и точность переключения.\n"
        "   - Пример: «Быстрый технологичный шоссейник для тех, кто хочет максимум эффективности на тренировках, групповых гонках и горных маршрутах.»\n"
        "4. Топ / легендарный (культовые флагманские серии и бренды с историей — Specialized Tarmac / S-Works / Roubaix, Canyon Aeroad / Ultimate, Pinarello Dogma, Colnago V4Rs / C68, Bianchi Oltre / Specialissima, Cervélo S5 / R5, Trek Madone / Émonda, Scott Foil / Addict RC, Wilier Filante — особенно в старших комплектациях Dura-Ace Di2 / SRAM Red / Campagnolo Super Record):\n"
        "   - ТОЛЬКО для этого уровня разрешены слова: «легендарный», «культовый», «икона», «эталон», «флагман».\n"
        "   - Для старых поколений или бюджетных версий известных серий (например, TCR Advanced или Tarmac на Tiagra/105) оценивай итоговый уровень ПО КОМПЛЕКТАЦИИ И ЦЕНЕ, а не только по названию модели.\n\n"
        "Важные правила:\n"
        "- supplier_price_rub — цена ИСХОДНОГО поста в рублях (целое число, БЕЗ добавления 15 000 — наценку прибавит код).\n"
        "- manufacturer_height_min / manufacturer_height_max — официальный диапазон роста производителя (поправку +2–3 см к нижней границе код прибавит сам).\n"
        "- year — всегда старайся определить реальный модельный год (4 цифры) и поколение (generation), если у линейки есть поколения.\n"
        "- НЕ дублируй информацию между «Комплектацией» и «info_summary»: в spec_frameset раскрой технологии рамы и карбона, а в info_summary — 1–2 предложения про сценарий использования и характер байка без повторного перечисления деталей из «Комплектации».\n"
        "- bike_type и bike_classes — только из списка: туринг, гравел, гоночныйэндуранс, эндуранс, шоссер, кроссач, аэрошоссер. Чётко различай туринги/байкпакинг (туринг) и гравийники (гравел).\n"
        "- is_electronic — true, если электронная трансмиссия (Di2 / AXS / EPS / WheelTop / L-TWOO eRX); is_carbon — true только если сама рама карбоновая (не путай с карбоновой вилкой на алюминиевой/стальной раме).\n"
        "- В info_summary запрещены слова «отзыв»/«гайд» и хэштеги. Вся карточка должна уверенно укладываться до 1000 видимых символов.\n\n"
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

    # Детерминированная корректировка минимального роста (+2–3 см к рекомендации производителя)
    raw_h_min = (
        parsed.get("manufacturer_height_min")
        if parsed.get("manufacturer_height_min") is not None
        else parsed.get("height_min")
    )
    raw_h_max = (
        parsed.get("manufacturer_height_max")
        if parsed.get("manufacturer_height_max") is not None
        else parsed.get("height_max")
    )
    adj_min, adj_max = adjust_rider_height_range(raw_h_min, raw_h_max, already_adjusted=False)
    parsed["height_min"] = adj_min
    parsed["height_max"] = adj_max
    parsed["height_adjusted"] = True

    # Детерминированная сверка статуса наличия
    avail_label, avail_tag = detect_availability_status(
        source_text, parsed.get("availability_status")
    )
    parsed["availability_label"] = avail_label
    parsed["availability_tag"] = avail_tag

    # Синхронизированные метаданные байка (для черновика и lrl_scheduled_posts)
    metadata = extract_bike_metadata(parsed, source_text=source_text)
    parsed["bike_type"] = metadata["bike_type"]
    parsed["is_electronic"] = metadata["is_electronic"]
    parsed["is_carbon"] = metadata["is_carbon"]
    parsed["metadata"] = metadata

    return parsed


# --- Асинхронная обёртка конвейера (без ИИ-генерации фото и без наложения logo_lrl.png) ---


async def prepare_opencycle_post(
    source_text: str,
    source_image_bytes: bytes,
) -> PreparedBikePost:
    """Анализирует пост через Gemini и возвращает готовый HTML-текст, исходное фото и метаданные."""
    parsed_result = await asyncio.to_thread(
        analyze_post_with_gemini, source_text, source_image_bytes
    )
    caption = format_post_caption(parsed_result, source_text=source_text)
    metadata = parsed_result.get("metadata") or extract_bike_metadata(
        parsed_result, source_text=source_text
    )

    return PreparedBikePost(
        caption=caption,
        photo_bytes=source_image_bytes,
        parsed_data=parsed_result,
        metadata=metadata,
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
