from __future__ import annotations

import asyncio
import os
import re
import secrets
import time
import html
import urllib.request
import json
from typing import Any
from aiohttp import web
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.types import (
    BufferedInputFile,
    InputMediaPhoto,
    InlineQueryResultPhoto,
    InlineQueryResultsButton,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    KeyboardButton,
    ReplyKeyboardMarkup,
)
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
from github_uploader import ADMIN_ID, resolve_repo_path, commit_file_to_github
from pressure_widget import send_pressure_widget
from opencycle_pipeline import (
    TELEGRAM_CAPTION_HARD_LIMIT,
    extract_bike_metadata,
    format_model_with_year,
    parse_price_edit_input,
    prepare_edited_caption_html,
    prepare_opencycle_post,
    rendered_caption_length,
    sync_metadata_from_caption,
    trigger_catalog_update_workflow,
    update_caption_price,
)
from supabase_queue import (
    cancel_pending_post,
    enqueue_post,
    format_msk_slot,
    get_post_by_id,
    is_supabase_configured,
    list_due_pending_posts,
    list_pending_posts,
    mark_post_failed,
    mark_post_published,
)
from radar_profiles import (
    CLASS_CODE_TO_VALUE,
    MAX_HEIGHT_CM,
    MAX_INSEAM_CM,
    MIN_HEIGHT_CM,
    MIN_INSEAM_CM,
    RADAR_BUDGET_OPTIONS,
    RADAR_CLASS_OPTIONS,
    RADAR_TASK_OPTIONS,
    TASK_CODE_TO_VALUE,
    build_demand_report,
    find_matching_catalog_bikes,
    format_cabinet_text,
    format_instant_matches_text,
    format_radar_match_notification,
    get_user_profile,
    is_telegram_forbidden_error,
    list_active_radar_profiles,
    mark_user_blocked,
    match_post_to_profile,
    parse_height_input,
    set_radar_active,
    upsert_user_profile,
    verify_telegram_init_data,
)

TOKEN = os.getenv("BOT_TOKEN")
WEBHOOK_HOST = os.getenv("RENDER_EXTERNAL_URL", "https://liferidelife-t03g.onrender.com")
WEBHOOK_PATH = "/webhook"
WEBHOOK_URL = f"{WEBHOOK_HOST}{WEBHOOK_PATH}"
CHANNEL_ID = os.getenv("CHANNEL_ID", "@LifeRideLife")

PRODUCTS_URL = "https://jora71441-design.github.io/LifeRideLife/products.json"
BASE_IMG_URL = "https://jora71441-design.github.io/LifeRideLife"
CHANNEL_CTA_TEXT = "🚲 Подобрать вариант под себя"
CHANNEL_CTA_URL = "https://t.me/liferidelife_bot/app?startapp=filter"
PITI4_URL = "https://t.me/Piti4"
CABINET_BUTTON_TEXT = "👤 Мой кабинет"
RADAR_NOTIFY_DELAY_SECONDS = 0.05

ALBUM_BUFFER_DELAY = 2.0
MAX_DRAFTS_IN_MEMORY = 20
IMAGE_DOC_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp")
SCHEDULER_INTERVAL_SECONDS = 60

_catalog_cache = {"timestamp": 0, "items": {}}
_album_buffers: dict[str, dict[str, Any]] = {}
_drafts: dict[str, dict[str, Any]] = {}
_admin_editing_draft_id: dict[int, str] = {}
_admin_photo_replace_draft_id: dict[int, str] = {}
_radar_sessions: dict[int, dict[str, Any]] = {}
_background_tasks: set[asyncio.Task[Any]] = set()
_scheduler_task: asyncio.Task[Any] | None = None
_publish_lock = asyncio.Lock()
_publishing_post_ids: set[str] = set()


def get_cached_products():
    now = time.time()
    if now - _catalog_cache["timestamp"] > 300 or not _catalog_cache["items"]:
        try:
            req = urllib.request.Request(
                PRODUCTS_URL,
                headers={"User-Agent": "LifeRideLifeBot/1.0"}
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                _catalog_cache["items"] = {str(item["id"]): item for item in data}
                _catalog_cache["timestamp"] = now
        except Exception as e:
            print(f"[WARN] Не удалось загрузить products.json: {e}")
    return _catalog_cache["items"]


def _load_catalog_items_list() -> list[dict[str, Any]]:
    """Возвращает актуальный список товаров из products.json (с fallback на локальный файл)."""
    items_map = get_cached_products()
    if items_map:
        return list(items_map.values())
    local_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "products.json")
    try:
        with open(local_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, list):
                return data
    except Exception as e:
        print(f"[WARN] Не удалось прочитать локальный products.json: {e}")
    return []


def _extract_command_payload(text: str | None) -> str:
    raw = (text or "").strip()
    parts = raw.split(maxsplit=1)
    return parts[1].strip() if len(parts) > 1 else ""


def _build_main_reply_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=CABINET_BUTTON_TEXT)]],
        resize_keyboard=True,
    )


def build_cabinet_keyboard(profile: dict[str, Any] | None) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text="⚙️ Настроить радар", callback_data="rad:start")]
    ]
    if profile:
        if profile.get("radar_active"):
            rows.append([InlineKeyboardButton(text="⏸ Пауза радара", callback_data="rad:pause")])
        else:
            rows.append([InlineKeyboardButton(text="▶️ Включить радар", callback_data="rad:resume")])
    rows.append([InlineKeyboardButton(text="🚲 Открыть каталог", url=CHANNEL_CTA_URL)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_radar_step2_keyboard(session: dict[str, Any]) -> InlineKeyboardMarkup:
    selected_types = set(session.get("bike_types") or [])
    selected_tasks = set(session.get("tasks") or [])
    buttons: list[InlineKeyboardButton] = []

    for code, canonical, label in RADAR_CLASS_OPTIONS:
        mark = "✅" if canonical in selected_types else "⬜"
        buttons.append(InlineKeyboardButton(text=f"{mark} {label}", callback_data=f"rad:cls:{code}"))
    for code, canonical, label in RADAR_TASK_OPTIONS:
        mark = "✅" if canonical in selected_tasks else "⬜"
        buttons.append(InlineKeyboardButton(text=f"{mark} {label}", callback_data=f"rad:tsk:{code}"))

    rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
    rows.append(
        [
            InlineKeyboardButton(text="✅ Готово", callback_data="rad:step3"),
            InlineKeyboardButton(text="❌ Отмена", callback_data="rad:cancel"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_radar_step3_keyboard() -> InlineKeyboardMarkup:
    budget_buttons = [
        InlineKeyboardButton(text=label, callback_data=f"rad:bdg:{code}")
        for code, _, label in RADAR_BUDGET_OPTIONS
    ]
    rows = [budget_buttons[i : i + 2] for i in range(0, len(budget_buttons), 2)]
    rows.append(
        [
            InlineKeyboardButton(text="⬅️ Назад", callback_data="rad:step2"),
            InlineKeyboardButton(text="❌ Отмена", callback_data="rad:cancel"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_radar_step4_keyboard(session: dict[str, Any]) -> InlineKeyboardMarkup:
    carbon_mark = "✅" if session.get("only_carbon") else "⬜"
    elec_mark = "✅" if session.get("only_electronic") else "⬜"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"{carbon_mark} Только карбон", callback_data="rad:flg:carbon")],
            [InlineKeyboardButton(text=f"{elec_mark} Только электроника", callback_data="rad:flg:electronic")],
            [
                InlineKeyboardButton(text="✅ Сохранить", callback_data="rad:save"),
                InlineKeyboardButton(text="⬅️ Назад", callback_data="rad:step3"),
            ],
        ]
    )


def build_radar_notification_keyboard(post_link: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="👀 Открыть пост", url=post_link),
                InlineKeyboardButton(text="💬 Написать @Piti4", url=PITI4_URL),
            ],
            [InlineKeyboardButton(text="⏸ Пауза радара", callback_data="rad:pause")],
        ]
    )


bot = Bot(token=TOKEN)
dp = Dispatcher()


async def _send_cabinet(chat_id: int, user_id: int, edit_message: types.Message | None = None) -> None:
    """Открывает или обновляет экран «👤 Мой кабинет»."""
    profile: dict[str, Any] | None = None
    if is_supabase_configured():
        try:
            profile = await asyncio.to_thread(get_user_profile, user_id)
        except Exception as e:
            print(f"[WARN] Не удалось загрузить профиль {user_id} из Supabase: {e}")

    text = format_cabinet_text(profile)
    keyboard = build_cabinet_keyboard(profile)
    if edit_message is not None:
        try:
            await edit_message.edit_text(text, parse_mode="HTML", reply_markup=keyboard)
            return
        except Exception:
            pass
    await bot.send_message(chat_id=chat_id, text=text, parse_mode="HTML", reply_markup=keyboard)


async def _start_radar_wizard(chat_id: int, user: types.User | None) -> None:
    """Запускает 4-шаговую анкету «Вело-радар» (Шаг 1: ввод роста)."""
    if not user:
        return
    if not is_supabase_configured():
        await bot.send_message(
            chat_id=chat_id,
            text="⚠️ «Вело-радар» временно недоступен — хранилище профилей не подключено.",
        )
        return

    existing: dict[str, Any] | None = None
    try:
        existing = await asyncio.to_thread(get_user_profile, user.id)
    except Exception as e:
        print(f"[WARN] Не удалось загрузить текущий профиль {user.id}: {e}")

    _radar_sessions[user.id] = {
        "step": "height",
        "telegram_id": user.id,
        "username": getattr(user, "username", None),
        "first_name": getattr(user, "first_name", None),
        "height_cm": existing.get("height_cm") if existing else None,
        "bike_types": list(existing.get("bike_types") or []) if existing else [],
        "tasks": list(existing.get("tasks") or []) if existing else [],
        "budget_max": existing.get("budget_max") if existing else None,
        "only_carbon": bool(existing.get("only_carbon", False)) if existing else False,
        "only_electronic": bool(existing.get("only_electronic", False)) if existing else False,
        "marketing_opt_in": bool(existing.get("marketing_opt_in", True)) if existing else True,
    }

    current_hint = (
        f"\nТекущий сохранённый рост: <b>{existing['height_cm']} см</b>."
        if existing and existing.get("height_cm")
        else ""
    )
    await bot.send_message(
        chat_id=chat_id,
        text=(
            "📡 <b>Вело-радар — Шаг 1 из 4</b>\n\n"
            "Напиши свой рост в сантиметрах числом (например, <code>178</code>).\n"
            f"Допустимый диапазон: от 140 до 215 см.{current_hint}"
        ),
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="rad:cancel")]]
        ),
    )


async def _handle_radar_height_input(message: types.Message) -> None:
    """Обрабатывает ввод роста (Шаг 1 анкеты «Вело-радар») и переходит к Шагу 2."""
    user = message.from_user
    if not user:
        return
    session = _radar_sessions.get(user.id)
    if not session or session.get("step") != "height":
        return

    height_cm = parse_height_input(message.text or "")
    if height_cm is None:
        await message.answer(
            "⚠️ Введи рост целым числом от <b>140</b> до <b>215</b> см (например, <code>178</code>).",
            parse_mode="HTML",
        )
        return

    session["height_cm"] = height_cm
    session["step"] = "classes"
    await message.answer(
        f"📡 <b>Вело-радар — Шаг 2 из 4</b>\n"
        f"Рост: <b>{height_cm} см</b>\n\n"
        "Выбери интересующие классы байка и задачи (можно несколько, либо сразу нажми «✅ Готово» — тогда подойдёт любой класс):",
        parse_mode="HTML",
        reply_markup=build_radar_step2_keyboard(session),
    )


@dp.message(Command("ping", "start"))
async def cmd_ping(message: types.Message):
    payload = _extract_command_payload(message.text)
    if payload.lower() == "radar":
        await _start_radar_wizard(message.chat.id, message.from_user)
        return

    if message.from_user and message.from_user.id == ADMIN_ID:
        await message.answer(
            "🟢 Помощник Life Ride Life на связи.\n"
            "• Перешли пост или альбом с велосипедом (OpenCycle) — подготовлю карточку для канала, затем можно сразу прислать готовое фото на замену.\n"
            "• /queue — очередь отложенных публикаций.\n"
            "• /demand — аналитика живого спроса по «Вело-радару».\n"
            "• /cabinet — личный кабинет и настройка «Вело-радара».\n"
            "• Отправь файл документом — залью в репозиторий GitHub.\n"
            "• Отправь /test_calc — протестировать микровиджет давления (Bot API 10.4).",
            reply_markup=_build_main_reply_keyboard(),
        )
    else:
        await message.answer(
            "👋 Привет! Я помощник Life Ride Life.\n"
            "• Нажми «👤 Мой кабинет» ниже, чтобы настроить «Вело-радар» — я подберу байки из наличия и первым пришлю новые варианты под твои параметры.\n"
            "• /cabinet — открыть личный кабинет\n"
            "• /calc — калькулятор давления в шинах",
            reply_markup=_build_main_reply_keyboard(),
        )


@dp.message(Command("cabinet"))
@dp.message(F.text == CABINET_BUTTON_TEXT)
async def cmd_cabinet(message: types.Message):
    """Открывает экран «👤 Мой кабинет»."""
    if not message.from_user:
        return
    await _send_cabinet(message.chat.id, message.from_user.id)


@dp.message(Command("demand"))
async def cmd_demand(message: types.Message):
    """Показывает сводку живого спроса по активным профилям «Вело-радара» (строго для администратора)."""
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return

    if not is_supabase_configured():
        await message.answer(
            "⚠️ Supabase не настроен: задай переменные окружения "
            "<code>SUPABASE_URL</code> и <code>SUPABASE_KEY</code>.",
            parse_mode="HTML",
        )
        return

    try:
        profiles = await asyncio.to_thread(list_active_radar_profiles)
    except Exception as e:
        await message.answer(
            f"❌ Не удалось загрузить аналитику спроса из Supabase:\n<code>{html.escape(str(e)[:400])}</code>",
            parse_mode="HTML",
        )
        return

    await message.answer(build_demand_report(profiles), parse_mode="HTML")


@dp.message(Command("test_calc", "calc"))
async def cmd_test_calc(message: types.Message):
    """Отправляет тестовый HTML-микровиджет калькулятора давления в шинах."""
    ok, err = await send_pressure_widget(message.chat.id)
    if not ok:
        await message.answer(
            f"⚠️ Не удалось отрисовать микровиджет <code>sendWidget</code>:\n"
            f"<code>{html.escape(err)}</code>",
            parse_mode="HTML"
        )


@dp.message(Command("cancel_edit"))
async def cmd_cancel_edit(message: types.Message):
    """Отменяет режим редактирования текста/цены или ожидания фото для администратора."""
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    canceled_text = _admin_editing_draft_id.pop(ADMIN_ID, None)
    canceled_photo = _admin_photo_replace_draft_id.pop(ADMIN_ID, None)
    if canceled_text or canceled_photo:
        await message.answer("↩️ Режим правки черновика отменён.")
    else:
        await message.answer("Сейчас нет активной правки черновика.")


@dp.message(Command("queue"))
async def cmd_queue(message: types.Message):
    """Показывает очередь отложенных публикаций из Supabase (строго для администратора)."""
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return

    if not is_supabase_configured():
        await message.answer(
            "⚠️ Supabase не настроен: задай переменные окружения "
            "<code>SUPABASE_URL</code> и <code>SUPABASE_KEY</code>.",
            parse_mode="HTML",
        )
        return

    try:
        posts = await asyncio.to_thread(list_pending_posts)
    except Exception as e:
        await message.answer(
            f"❌ Не удалось загрузить очередь из Supabase:\n<code>{html.escape(str(e)[:400])}</code>",
            parse_mode="HTML",
        )
        return

    text, keyboard = _render_queue_view(posts)
    await message.answer(text, parse_mode="HTML", reply_markup=keyboard)


def _is_image_document(doc: types.Document) -> bool:
    mime = (doc.mime_type or "").lower()
    if mime.startswith("image/"):
        return True
    filename = (doc.file_name or "").lower()
    return filename.endswith(IMAGE_DOC_EXTENSIONS)


@dp.message(F.document)
async def handle_admin_document(message: types.Message):
    """Принимает фото-документы для замены фото в активном черновике либо файлы кода для GitHub."""
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return

    doc = message.document
    filename = doc.file_name or "uploaded_file"

    # Если прислан image document (без сжатия) при активном черновике — заменяем фото карточки КАК ЕСТЬ
    if not _is_forwarded_message(message) and _is_image_document(doc):
        explicit_replace = bool(_admin_photo_replace_draft_id.get(ADMIN_ID))
        has_repo_caption = bool((message.caption or "").strip())
        target_draft = _get_target_draft_for_photo_replace(message.chat.id)
        if target_draft and (explicit_replace or not has_repo_caption):
            try:
                file_info = await bot.get_file(doc.file_id)
                file_io = await bot.download_file(file_info.file_path)
                photo_bytes = file_io.read()
                await _replace_draft_photo(target_draft, photo_bytes, filename)
            except Exception as e:
                await message.answer(
                    f"❌ Не удалось заменить фото:\n<code>{html.escape(str(e)[:400])}</code>",
                    parse_mode="HTML",
                )
            return

    status_msg = await message.answer(
        f"⏳ Загружаю <code>{html.escape(filename)}</code> в GitHub...",
        parse_mode="HTML"
    )

    try:
        file_info = await bot.get_file(doc.file_id)
        file_io = await bot.download_file(file_info.file_path)
        file_bytes = file_io.read()

        repo_path = resolve_repo_path(filename, message.caption)
        success, report = commit_file_to_github(file_bytes, repo_path)
        await status_msg.edit_text(
            report,
            parse_mode="HTML",
            disable_web_page_preview=True
        )
    except Exception as e:
        await status_msg.edit_text(
            f"❌ Ошибка обработки файла: <code>{html.escape(str(e))}</code>",
            parse_mode="HTML"
        )


# --- Конвейер подготовки и публикации карточек велосипедов (OpenCycle) ---


def _is_forwarded_message(message: types.Message) -> bool:
    return bool(
        getattr(message, "forward_origin", None)
        or getattr(message, "forward_date", None)
        or getattr(message, "forward_from", None)
        or getattr(message, "forward_from_chat", None)
        or getattr(message, "forward_sender_name", None)
    )


def _spawn_background_task(coro) -> asyncio.Task[Any]:
    task = asyncio.create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return task


def _build_draft_keyboard(draft_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ В канал сейчас",
                    callback_data=f"oc:pub:{draft_id}",
                ),
                InlineKeyboardButton(
                    text="🗓 В очередь",
                    callback_data=f"oc:queue:{draft_id}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🖼 Заменить фото",
                    callback_data=f"oc:photo:{draft_id}",
                ),
                InlineKeyboardButton(
                    text="✏️ Править текст/цену",
                    callback_data=f"oc:edit:{draft_id}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="❌ Отмена",
                    callback_data=f"oc:cancel:{draft_id}",
                )
            ],
        ]
    )


def build_channel_post_keyboard() -> InlineKeyboardMarkup:
    """Формирует инлайн-кнопку под постом в канале @LifeRideLife (строго url, не web_app)."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=CHANNEL_CTA_TEXT,
                    url=CHANNEL_CTA_URL,
                )
            ]
        ]
    )


def _pick_best_profile_photo(photos: list[dict[str, Any]]) -> dict[str, Any]:
    """Выбирает главное профильное фото (приоритет первому горизонтальному кадру)."""
    for item in photos:
        if item.get("width", 0) >= item.get("height", 0):
            return item
    return photos[0]


def _save_draft(draft: dict[str, Any]) -> None:
    while len(_drafts) >= MAX_DRAFTS_IN_MEMORY:
        oldest_key = next(iter(_drafts))
        _drafts.pop(oldest_key, None)
    _drafts[draft["draft_id"]] = draft


def _extract_short_draft_title(draft: dict[str, Any]) -> str:
    """Формирует короткое название модели для отображения в очереди /queue."""
    parsed = draft.get("parsed_data") or {}
    brand = (parsed.get("brand") or "").strip()
    model = (parsed.get("model") or "").strip()
    if brand or model:
        title = format_model_with_year(
            brand=brand,
            model_name=model,
            year=str(parsed.get("year") or ""),
            generation=str(parsed.get("generation") or ""),
            source_text=draft.get("source_text", ""),
        )
        if title and title != "Уточняется":
            return title[:120]

    plain = html.unescape(re.sub(r"<[^>]+>", "", draft.get("caption") or ""))
    for line in plain.splitlines():
        clean = line.strip()
        if clean:
            return clean[:120]
    return "Велосипед Life Ride Life"


def _get_target_draft_for_photo_replace(chat_id: int) -> dict[str, Any] | None:
    """Возвращает черновик для замены фото (сначала явно выбранный, иначе последний активный)."""
    explicit_id = _admin_photo_replace_draft_id.get(ADMIN_ID)
    if explicit_id:
        draft = _drafts.get(explicit_id)
        if draft and draft.get("status") == "ready" and draft.get("chat_id") == chat_id:
            return draft
        _admin_photo_replace_draft_id.pop(ADMIN_ID, None)

    for draft in reversed(list(_drafts.values())):
        if draft.get("status") == "ready" and draft.get("chat_id") == chat_id:
            return draft
    return None


async def _replace_draft_photo(
    draft: dict[str, Any],
    new_photo_bytes: bytes,
    filename: str,
) -> None:
    """Заменяет фото в активном черновике КАК ЕСТЬ (без logo_lrl.png) и обновляет превью."""
    draft_id = draft["draft_id"]
    chat_id = draft["chat_id"]
    draft["photo_bytes"] = new_photo_bytes
    draft["photo_filename"] = filename or f"life_ride_life_{draft_id}.jpg"
    if _admin_photo_replace_draft_id.get(ADMIN_ID) == draft_id:
        _admin_photo_replace_draft_id.pop(ADMIN_ID, None)

    media = InputMediaPhoto(
        media=BufferedInputFile(new_photo_bytes, filename=draft["photo_filename"]),
        caption=draft["caption"],
        parse_mode="HTML",
    )
    try:
        edited_msg = await bot.edit_message_media(
            chat_id=chat_id,
            message_id=draft["preview_message_id"],
            media=media,
            reply_markup=_build_draft_keyboard(draft_id),
        )
        if isinstance(edited_msg, types.Message) and edited_msg.photo:
            draft["photo_file_id"] = edited_msg.photo[-1].file_id
    except Exception:
        new_msg = await bot.send_photo(
            chat_id=chat_id,
            photo=BufferedInputFile(new_photo_bytes, filename=draft["photo_filename"]),
            caption=draft["caption"],
            parse_mode="HTML",
            reply_markup=_build_draft_keyboard(draft_id),
        )
        draft["preview_message_id"] = new_msg.message_id
        if new_msg.photo:
            draft["photo_file_id"] = new_msg.photo[-1].file_id

    await bot.send_message(
        chat_id=chat_id,
        text="✅ Фото обновлено в превью (без изменений и водяных знаков). Можно публиковать или ставить в очередь!",
    )


async def _run_opencycle_pipeline(
    chat_id: int,
    source_text: str,
    photos: list[dict[str, Any]],
) -> None:
    """Скачивает исходное фото, генерирует текст карточки через Gemini и шлёт превью с исходным фото."""
    status_msg = await bot.send_message(
        chat_id=chat_id,
        text="⏳ Анализирую модель и готовлю текст карточки...",
    )

    try:
        main_photo = _pick_best_profile_photo(photos)
        file_info = await bot.get_file(main_photo["file_id"])
        file_io = await bot.download_file(file_info.file_path)
        source_photo_bytes = file_io.read()

        prepared = await prepare_opencycle_post(source_text, source_photo_bytes)

        draft_id = secrets.token_hex(4)
        photo_filename = f"life_ride_life_{draft_id}.jpg"
        preview_msg = await bot.send_photo(
            chat_id=chat_id,
            photo=BufferedInputFile(
                prepared.photo_bytes,
                filename=photo_filename,
            ),
            caption=prepared.caption,
            parse_mode="HTML",
            reply_markup=_build_draft_keyboard(draft_id),
        )
        preview_file_id = (
            preview_msg.photo[-1].file_id
            if preview_msg.photo
            else main_photo["file_id"]
        )

        _save_draft(
            {
                "draft_id": draft_id,
                "chat_id": chat_id,
                "source_text": source_text,
                "photo_bytes": prepared.photo_bytes,
                "photo_file_id": preview_file_id,
                "photo_filename": photo_filename,
                "caption": prepared.caption,
                "parsed_data": prepared.parsed_data,
                "metadata": prepared.metadata
                or extract_bike_metadata(prepared.parsed_data, source_text),
                "preview_message_id": preview_msg.message_id,
                "status": "ready",
            }
        )

        try:
            await status_msg.delete()
        except Exception:
            pass
    except Exception as e:
        await status_msg.edit_text(
            f"❌ Не удалось подготовить карточку:\n<code>{html.escape(str(e)[:3500])}</code>",
            parse_mode="HTML",
        )


async def _flush_album_after_delay(buffer_key: str) -> None:
    try:
        await asyncio.sleep(ALBUM_BUFFER_DELAY)
    except asyncio.CancelledError:
        return

    entry = _album_buffers.pop(buffer_key, None)
    if not entry or not entry.get("photos"):
        return

    await _run_opencycle_pipeline(
        chat_id=entry["chat_id"],
        source_text=entry.get("caption", ""),
        photos=entry["photos"],
    )


@dp.message(F.photo)
async def handle_admin_photo(message: types.Message):
    """Обрабатывает пересланные посты/альбомы (OpenCycle) и прямую загрузку фото для замены в черновике."""
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return

    best_size = message.photo[-1]

    # Непересланное фото от админа: если есть активный черновик — сразу заменяем фото в превью КАК ЕСТЬ
    if not _is_forwarded_message(message):
        target_draft = _get_target_draft_for_photo_replace(message.chat.id)
        if not target_draft:
            return
        try:
            file_info = await bot.get_file(best_size.file_id)
            file_io = await bot.download_file(file_info.file_path)
            new_photo_bytes = file_io.read()
            await _replace_draft_photo(
                target_draft,
                new_photo_bytes,
                f"life_ride_life_{target_draft['draft_id']}.jpg",
            )
        except Exception as e:
            await message.answer(
                f"❌ Не удалось заменить фото:\n<code>{html.escape(str(e)[:400])}</code>",
                parse_mode="HTML",
            )
        return

    photo_meta = {
        "file_id": best_size.file_id,
        "width": best_size.width or 0,
        "height": best_size.height or 0,
    }
    caption_part = (message.caption or "").strip()

    if message.media_group_id:
        buffer_key = f"{message.chat.id}:{message.media_group_id}"
        entry = _album_buffers.get(buffer_key)
        if entry is None:
            entry = {
                "chat_id": message.chat.id,
                "caption": caption_part,
                "photos": [photo_meta],
                "task": None,
            }
            _album_buffers[buffer_key] = entry
        else:
            entry["photos"].append(photo_meta)
            if caption_part and not entry["caption"]:
                entry["caption"] = caption_part
            prev_task = entry.get("task")
            if prev_task and not prev_task.done():
                prev_task.cancel()

        entry["task"] = _spawn_background_task(_flush_album_after_delay(buffer_key))
        return

    _spawn_background_task(
        _run_opencycle_pipeline(
            chat_id=message.chat.id,
            source_text=caption_part,
            photos=[photo_meta],
        )
    )


@dp.message(F.text)
async def handle_admin_draft_edit(message: types.Message):
    """Обрабатывает ввод роста в анкете «Вело-радар» и ответ администратора в режиме «✏️ Править текст/цену»."""
    if not message.from_user:
        return
    if _is_forwarded_message(message):
        return

    raw_text = (message.text or "").strip()
    if not raw_text or raw_text.startswith("/"):
        return

    radar_session = _radar_sessions.get(message.from_user.id)
    if radar_session and radar_session.get("step") == "height":
        await _handle_radar_height_input(message)
        return

    if message.from_user.id != ADMIN_ID:
        return

    draft_id = _admin_editing_draft_id.get(ADMIN_ID)
    if not draft_id:
        return

    draft = _drafts.get(draft_id)
    if not draft or draft.get("status") != "ready":
        _admin_editing_draft_id.pop(ADMIN_ID, None)
        await message.answer("⚠️ Активный черновик не найден или уже закрыт.")
        return

    new_price = parse_price_edit_input(raw_text)
    if new_price is not None:
        updated_caption = update_caption_price(draft["caption"], new_price)
        feedback = "✅ Цена и хэштег бюджета обновлены."
    else:
        updated_caption = prepare_edited_caption_html(raw_text)
        feedback = "✅ Текст карточки обновлён."

    visible_len = rendered_caption_length(updated_caption)
    if visible_len > TELEGRAM_CAPTION_HARD_LIMIT:
        await message.answer(
            f"⚠️ Текст слишком длинный: {visible_len} символов "
            f"(лимит подписи к фото — {TELEGRAM_CAPTION_HARD_LIMIT}). "
            "Сократи текст и отправь его снова, либо /cancel_edit."
        )
        return

    draft["caption"] = updated_caption
    base_metadata = draft.get("metadata") or extract_bike_metadata(
        draft.get("parsed_data") or {},
        draft.get("source_text", ""),
    )
    updated_metadata = sync_metadata_from_caption(base_metadata, updated_caption)
    if new_price is not None:
        updated_metadata["price_rub"] = new_price
    draft["metadata"] = updated_metadata
    _admin_editing_draft_id.pop(ADMIN_ID, None)

    try:
        await bot.edit_message_caption(
            chat_id=draft["chat_id"],
            message_id=draft["preview_message_id"],
            caption=updated_caption,
            parse_mode="HTML",
            reply_markup=_build_draft_keyboard(draft_id),
        )
    except Exception:
        new_msg = await bot.send_photo(
            chat_id=draft["chat_id"],
            photo=BufferedInputFile(
                draft["photo_bytes"],
                filename=draft.get("photo_filename", f"life_ride_life_{draft_id}.jpg"),
            ),
            caption=updated_caption,
            parse_mode="HTML",
            reply_markup=_build_draft_keyboard(draft_id),
        )
        draft["preview_message_id"] = new_msg.message_id
        if new_msg.photo:
            draft["photo_file_id"] = new_msg.photo[-1].file_id

    await message.answer(feedback)


# --- Очередь отложенных публикаций (Supabase lrl_scheduled_posts) ---


def _render_queue_view(posts: list[dict[str, Any]]) -> tuple[str, InlineKeyboardMarkup | None]:
    """Формирует текст и инлайн-клавиатуру для админ-команды /queue."""
    if not posts:
        return "📭 Очередь отложенных публикаций пуста.", None

    lines = [f"🗓 <b>Очередь публикаций</b> (всего: {len(posts)})\n"]
    buttons: list[list[InlineKeyboardButton]] = []

    for idx, post in enumerate(posts, start=1):
        slot_raw = post.get("scheduled_at")
        try:
            slot_label = format_msk_slot(slot_raw) if slot_raw else "время не задано"
        except Exception:
            slot_label = str(slot_raw or "время не задано")
        title = (post.get("title") or "Без названия").strip()
        lines.append(f"{idx}. <b>{html.escape(slot_label)}</b> — {html.escape(title)}")

        # Telegram ограничивает клавиатуру 100 кнопками (до 30 постов = 60 кнопок)
        if idx <= 30 and post.get("id") is not None:
            post_id = str(post["id"])
            buttons.append(
                [
                    InlineKeyboardButton(
                        text=f"🚀 Сейчас #{idx}",
                        callback_data=f"q:now:{post_id}",
                    ),
                    InlineKeyboardButton(
                        text=f"🗑 Удалить #{idx}",
                        callback_data=f"q:del:{post_id}",
                    ),
                ]
            )

    keyboard = InlineKeyboardMarkup(inline_keyboard=buttons) if buttons else None
    return "\n".join(lines), keyboard


def _extract_post_meta_from_scheduled_row(row: dict[str, Any], caption_html: str) -> dict[str, Any]:
    """Собирает метаданные поста из колонок lrl_scheduled_posts с fallback на парсинг caption_html."""
    meta: dict[str, Any] = {
        "height_min": row.get("height_min"),
        "height_max": row.get("height_max"),
        "price_rub": row.get("price_rub"),
        "bike_type": row.get("bike_type"),
        "is_electronic": row.get("is_electronic"),
        "is_carbon": row.get("is_carbon"),
    }
    if (
        meta["height_min"] is None
        or meta["price_rub"] is None
        or not meta["bike_type"]
        or meta["is_electronic"] is None
        or meta["is_carbon"] is None
    ):
        parsed = sync_metadata_from_caption({}, caption_html)
        for key in ("height_min", "height_max", "price_rub", "bike_type", "is_electronic", "is_carbon"):
            if meta.get(key) is None:
                meta[key] = parsed.get(key)
    return meta


async def notify_matching_radar_users(
    post_meta: dict[str, Any],
    title: str,
    post_link: str,
) -> dict[str, int]:
    """Точечно рассылает уведомление пользователям с активным «Вело-радаром», чей профиль совпал с постом."""
    stats = {"matched": 0, "sent": 0, "blocked": 0, "errors": 0}
    if not is_supabase_configured():
        return stats

    try:
        profiles = await asyncio.to_thread(list_active_radar_profiles)
    except Exception as e:
        print(f"[WARN] Не удалось загрузить активные профили «Вело-радара»: {e}")
        return stats

    matched_profiles = [
        prof for prof in profiles if match_post_to_profile(prof, post_meta, require_active=True)
    ]
    stats["matched"] = len(matched_profiles)
    if not matched_profiles:
        return stats

    keyboard = build_radar_notification_keyboard(post_link)
    for idx, prof in enumerate(matched_profiles):
        tg_id = prof.get("telegram_id")
        if not tg_id:
            continue
        text = format_radar_match_notification(prof, post_meta, title, post_link)
        try:
            await bot.send_message(
                chat_id=int(tg_id),
                text=text,
                parse_mode="HTML",
                reply_markup=keyboard,
                disable_web_page_preview=False,
            )
            stats["sent"] += 1
        except Exception as send_err:
            if is_telegram_forbidden_error(send_err):
                stats["blocked"] += 1
                try:
                    await asyncio.to_thread(mark_user_blocked, int(tg_id))
                except Exception as db_err:
                    print(f"[WARN] Не удалось пометить is_blocked=true для {tg_id}: {db_err}")
            else:
                stats["errors"] += 1
                print(f"[WARN] Ошибка отправки радар-уведомления пользователю {tg_id}: {send_err}")

        if idx + 1 < len(matched_profiles):
            await asyncio.sleep(RADAR_NOTIFY_DELAY_SECONDS)

    return stats


async def _publish_scheduled_post(post: dict[str, Any]) -> tuple[bool, str]:
    """Публикует одну отложенную запись в канал @LifeRideLife, защищаясь от двойной отправки."""
    post_id = str(post["id"])
    title = (post.get("title") or "Пост Life Ride Life").strip()

    async with _publish_lock:
        if post_id in _publishing_post_ids:
            return False, "Пост уже публикуется."
        _publishing_post_ids.add(post_id)

        try:
            fresh = await asyncio.to_thread(get_post_by_id, post_id)
            if not fresh or fresh.get("status") != "pending":
                return False, "Пост уже опубликован или удалён из очереди."

            admin_chat_id = int(fresh.get("admin_chat_id") or ADMIN_ID)
            title = (fresh.get("title") or title).strip()
            photo_file_id = (fresh.get("photo_file_id") or "").strip()
            caption_html = fresh.get("caption_html") or ""

            if not photo_file_id:
                raise RuntimeError("У записи в очереди отсутствует photo_file_id.")

            sent = await bot.send_photo(
                chat_id=CHANNEL_ID,
                photo=photo_file_id,
                caption=caption_html,
                parse_mode="HTML",
                reply_markup=build_channel_post_keyboard(),
            )

            await asyncio.to_thread(mark_post_published, post_id, sent.message_id)
            wf_ok, wf_msg = await asyncio.to_thread(trigger_catalog_update_workflow)

            channel_slug = CHANNEL_ID.lstrip("@")
            post_link = f"https://t.me/{channel_slug}/{sent.message_id}"

            post_meta = _extract_post_meta_from_scheduled_row(fresh, caption_html)
            radar_stats = await notify_matching_radar_users(post_meta, title, post_link)
            radar_line = (
                f"\n📡 Вело-радар: уведомлено {radar_stats['sent']} из {radar_stats['matched']}"
                if radar_stats["matched"] > 0
                else ""
            )

            wf_icon = "✅" if wf_ok else "⚠️"
            try:
                await bot.send_message(
                    chat_id=admin_chat_id,
                    text=(
                        f"✅ Отложенный пост опубликован в канале Life Ride Life!\n"
                        f"🚲 {html.escape(title)}\n"
                        f"🔗 {post_link}\n"
                        f"{wf_icon} Mini App: {html.escape(wf_msg)}"
                        f"{radar_line}"
                    ),
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                )
            except Exception as notify_err:
                print(f"[WARN] Не удалось уведомить админа о публикации поста {post_id}: {notify_err}")

            return True, post_link
        except Exception as e:
            err_str = str(e)
            try:
                await asyncio.to_thread(mark_post_failed, post_id, err_str)
            except Exception as db_err:
                print(f"[ERROR] Не удалось записать status=failed для поста {post_id}: {db_err}")

            admin_chat_id = int(post.get("admin_chat_id") or ADMIN_ID)
            try:
                await bot.send_message(
                    chat_id=admin_chat_id,
                    text=(
                        f"❌ Ошибка публикации отложенного поста <b>{html.escape(title)}</b>:\n"
                        f"<code>{html.escape(err_str[:800])}</code>"
                    ),
                    parse_mode="HTML",
                )
            except Exception as notify_err:
                print(f"[WARN] Не удалось уведомить админа об ошибке поста {post_id}: {notify_err}")

            return False, err_str
        finally:
            _publishing_post_ids.discard(post_id)


async def _scheduled_publisher_loop() -> None:
    """Фоновый планировщик: раз в 60 секунд проверяет и публикует готовые посты из Supabase."""
    print(f"Фоновый планировщик публикаций запущен (интервал: {SCHEDULER_INTERVAL_SECONDS}с)")
    while True:
        try:
            if is_supabase_configured():
                due_posts = await asyncio.to_thread(list_due_pending_posts)
                for post in due_posts:
                    await _publish_scheduled_post(post)
        except asyncio.CancelledError:
            print("Фоновый планировщик публикаций остановлен.")
            raise
        except Exception as e:
            print(f"[WARN] Ошибка цикла планировщика публикаций: {e}")

        await asyncio.sleep(SCHEDULER_INTERVAL_SECONDS)


@dp.callback_query(F.data.startswith("rad:"))
async def handle_radar_callback(callback: types.CallbackQuery):
    """Обрабатывает кнопки Личного кабинета и 4-шаговой анкеты «Вело-радар»."""
    user = callback.from_user
    if not user:
        return
    user_id = user.id
    chat_id = callback.message.chat.id if callback.message else user_id
    parts = (callback.data or "").split(":")
    action = parts[1] if len(parts) > 1 else ""
    value = parts[2] if len(parts) > 2 else ""

    if action == "cab":
        await callback.answer()
        await _send_cabinet(chat_id, user_id, edit_message=callback.message)
        return

    if action == "start":
        await callback.answer("Запускаю настройку «Вело-радара»")
        await _start_radar_wizard(chat_id, user)
        return

    if action == "cancel":
        _radar_sessions.pop(user_id, None)
        await callback.answer("Настройка отменена")
        if callback.message:
            try:
                await callback.message.edit_text("↩️ Настройка «Вело-радара» отменена.")
                return
            except Exception:
                pass
        await bot.send_message(chat_id=chat_id, text="↩️ Настройка «Вело-радара» отменена.")
        return

    if action in ("pause", "resume"):
        if not is_supabase_configured():
            await callback.answer("Хранилище профилей временно недоступно.", show_alert=True)
            return
        new_active = action == "resume"
        try:
            await asyncio.to_thread(set_radar_active, user_id, new_active)
        except Exception as e:
            await callback.answer(f"Ошибка сохранения: {str(e)[:120]}", show_alert=True)
            return

        msg_text = getattr(callback.message, "text", "") or ""
        if new_active:
            await callback.answer("▶️ Вело-радар включён!")
            await _send_cabinet(chat_id, user_id, edit_message=callback.message)
        else:
            await callback.answer("⏸ Вело-радар поставлен на паузу")
            if "Мой кабинет" in msg_text:
                await _send_cabinet(chat_id, user_id, edit_message=callback.message)
            else:
                if callback.message:
                    try:
                        await callback.message.edit_reply_markup(reply_markup=None)
                    except Exception:
                        pass
                await bot.send_message(
                    chat_id=chat_id,
                    text="⏸ «Вело-радар» поставлен на паузу. Включить его обратно можно в разделе «👤 Мой кабинет».",
                )
        return

    session = _radar_sessions.get(user_id)
    if not session:
        await callback.answer("Сессия настройки устарела — нажми «⚙️ Настроить радар».", show_alert=True)
        return

    if action == "cls":
        canonical = CLASS_CODE_TO_VALUE.get(value)
        if canonical:
            selected = list(session.get("bike_types") or [])
            if canonical in selected:
                selected.remove(canonical)
            else:
                selected.append(canonical)
            session["bike_types"] = selected
        await callback.answer()
        if callback.message:
            try:
                await callback.message.edit_reply_markup(reply_markup=build_radar_step2_keyboard(session))
            except Exception:
                pass
        return

    if action == "tsk":
        canonical = TASK_CODE_TO_VALUE.get(value)
        if canonical:
            selected = list(session.get("tasks") or [])
            if canonical in selected:
                selected.remove(canonical)
            else:
                selected.append(canonical)
            session["tasks"] = selected
        await callback.answer()
        if callback.message:
            try:
                await callback.message.edit_reply_markup(reply_markup=build_radar_step2_keyboard(session))
            except Exception:
                pass
        return

    if action == "step2":
        session["step"] = "classes"
        await callback.answer()
        step2_text = (
            f"📡 <b>Вело-радар — Шаг 2 из 4</b>\n"
            f"Рост: <b>{session.get('height_cm')} см</b>\n\n"
            "Выбери интересующие классы байка и задачи (можно несколько, либо сразу нажми «✅ Готово» — тогда подойдёт любой класс):"
        )
        if callback.message:
            try:
                await callback.message.edit_text(
                    step2_text,
                    parse_mode="HTML",
                    reply_markup=build_radar_step2_keyboard(session),
                )
                return
            except Exception:
                pass
        await bot.send_message(
            chat_id=chat_id,
            text=step2_text,
            parse_mode="HTML",
            reply_markup=build_radar_step2_keyboard(session),
        )
        return

    if action == "step3":
        session["step"] = "budget"
        await callback.answer()
        step3_text = (
            "📡 <b>Вело-радар — Шаг 3 из 4</b>\n\n"
            "Выбери ориентировочный бюджет (помощник также учтёт интересные варианты чуть выше порога до +10%):"
        )
        if callback.message:
            try:
                await callback.message.edit_text(
                    step3_text,
                    parse_mode="HTML",
                    reply_markup=build_radar_step3_keyboard(),
                )
                return
            except Exception:
                pass
        await bot.send_message(
            chat_id=chat_id,
            text=step3_text,
            parse_mode="HTML",
            reply_markup=build_radar_step3_keyboard(),
        )
        return

    if action == "bdg":
        session["budget_max"] = None if value == "none" else int(value)
        session["step"] = "prefs"
        await callback.answer()
        step4_text = (
            "📡 <b>Вело-радар — Шаг 4 из 4</b>\n\n"
            "Отметь дополнительные пожелания (необязательно) и нажми «✅ Сохранить»:"
        )
        if callback.message:
            try:
                await callback.message.edit_text(
                    step4_text,
                    parse_mode="HTML",
                    reply_markup=build_radar_step4_keyboard(session),
                )
                return
            except Exception:
                pass
        await bot.send_message(
            chat_id=chat_id,
            text=step4_text,
            parse_mode="HTML",
            reply_markup=build_radar_step4_keyboard(session),
        )
        return

    if action == "flg":
        if value == "carbon":
            session["only_carbon"] = not bool(session.get("only_carbon"))
        elif value == "electronic":
            session["only_electronic"] = not bool(session.get("only_electronic"))
        await callback.answer()
        if callback.message:
            try:
                await callback.message.edit_reply_markup(reply_markup=build_radar_step4_keyboard(session))
            except Exception:
                pass
        return

    if action == "save":
        if not is_supabase_configured():
            await callback.answer("Хранилище профилей временно недоступно.", show_alert=True)
            return
        await callback.answer("Сохраняю профиль и ищу варианты из наличия...")

        profile_payload = {
            "telegram_id": user_id,
            "username": getattr(user, "username", None),
            "first_name": getattr(user, "first_name", None),
            "height_cm": session.get("height_cm"),
            "budget_max": session.get("budget_max"),
            "bike_types": session.get("bike_types") or [],
            "tasks": session.get("tasks") or [],
            "only_carbon": bool(session.get("only_carbon", False)),
            "only_electronic": bool(session.get("only_electronic", False)),
            "radar_active": True,
            "marketing_opt_in": bool(session.get("marketing_opt_in", True)),
            "is_blocked": False,
        }
        try:
            saved_profile = await asyncio.to_thread(upsert_user_profile, profile_payload)
        except Exception as e:
            await bot.send_message(
                chat_id=chat_id,
                text=f"❌ Не удалось сохранить профиль «Вело-радара»:\n<code>{html.escape(str(e)[:400])}</code>",
                parse_mode="HTML",
            )
            return

        _radar_sessions.pop(user_id, None)
        catalog_items = await asyncio.to_thread(_load_catalog_items_list)
        matched_bikes = find_matching_catalog_bikes(saved_profile, catalog_items, limit=3)

        result_text = format_instant_matches_text(matched_bikes)
        result_kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="👤 Мой кабинет", callback_data="rad:cab")],
                [InlineKeyboardButton(text="🚲 Открыть каталог", url=CHANNEL_CTA_URL)],
            ]
        )
        if callback.message:
            try:
                await callback.message.edit_text(
                    result_text,
                    parse_mode="HTML",
                    reply_markup=result_kb,
                    disable_web_page_preview=True,
                )
                return
            except Exception:
                pass
        await bot.send_message(
            chat_id=chat_id,
            text=result_text,
            parse_mode="HTML",
            reply_markup=result_kb,
            disable_web_page_preview=True,
        )
        return

    await callback.answer("Неизвестное действие.", show_alert=True)


@dp.callback_query(F.data.startswith("q:"))
async def handle_queue_callback(callback: types.CallbackQuery):
    """Обрабатывает кнопки управления очередью (/queue): «🚀 Сейчас» и «🗑 Удалить»."""
    if not callback.from_user or callback.from_user.id != ADMIN_ID:
        await callback.answer("Недостаточно прав.", show_alert=True)
        return

    if not is_supabase_configured():
        await callback.answer("Supabase не настроен.", show_alert=True)
        return

    parts = (callback.data or "").split(":", 2)
    if len(parts) != 3:
        await callback.answer("Некорректная команда.", show_alert=True)
        return

    _, action, post_id = parts

    if action == "now":
        try:
            post = await asyncio.to_thread(get_post_by_id, post_id)
        except Exception as e:
            await callback.answer(f"Ошибка Supabase: {str(e)[:120]}", show_alert=True)
            return

        if not post or post.get("status") != "pending":
            await callback.answer("Пост уже опубликован или удалён из очереди.", show_alert=True)
        else:
            await callback.answer("Публикую пост в канал сейчас...")
            await _publish_scheduled_post(post)

    elif action == "del":
        try:
            canceled = await asyncio.to_thread(cancel_pending_post, post_id)
        except Exception as e:
            await callback.answer(f"Ошибка Supabase: {str(e)[:120]}", show_alert=True)
            return

        await callback.answer("🗑 Пост удалён из очереди." if canceled else "Пост уже не в очереди.")
    else:
        await callback.answer("Неизвестное действие.", show_alert=True)
        return

    # Обновляем сообщение со списком очереди
    try:
        remaining = await asyncio.to_thread(list_pending_posts)
        text, keyboard = _render_queue_view(remaining)
        if callback.message:
            await callback.message.edit_text(text, parse_mode="HTML", reply_markup=keyboard)
    except Exception:
        pass


@dp.callback_query(F.data.startswith("oc:"))
async def handle_opencycle_callback(callback: types.CallbackQuery):
    """Обрабатывает кнопки превью карточки велосипеда (строго для администратора)."""
    if not callback.from_user or callback.from_user.id != ADMIN_ID:
        await callback.answer("Недостаточно прав.", show_alert=True)
        return

    parts = (callback.data or "").split(":", 2)
    if len(parts) != 3:
        await callback.answer("Некорректная команда.", show_alert=True)
        return

    _, action, draft_id = parts
    draft = _drafts.get(draft_id)
    if not draft:
        await callback.answer("Черновик не найден или устарел.", show_alert=True)
        return

    if action == "pub":
        if draft.get("status") != "ready":
            await callback.answer("Этот черновик уже обработан.", show_alert=True)
            return
        draft["status"] = "publishing"
        await callback.answer("Публикую в канал Life Ride Life...")

        try:
            sent = await bot.send_photo(
                chat_id=CHANNEL_ID,
                photo=BufferedInputFile(
                    draft["photo_bytes"],
                    filename=draft.get("photo_filename", f"life_ride_life_{draft_id}.jpg"),
                ),
                caption=draft["caption"],
                parse_mode="HTML",
                reply_markup=build_channel_post_keyboard(),
            )
            draft["status"] = "published"
            if _admin_editing_draft_id.get(ADMIN_ID) == draft_id:
                _admin_editing_draft_id.pop(ADMIN_ID, None)
            if _admin_photo_replace_draft_id.get(ADMIN_ID) == draft_id:
                _admin_photo_replace_draft_id.pop(ADMIN_ID, None)

            try:
                await bot.edit_message_reply_markup(
                    chat_id=draft["chat_id"],
                    message_id=draft["preview_message_id"],
                    reply_markup=None,
                )
            except Exception:
                pass

            wf_ok, wf_msg = await asyncio.to_thread(trigger_catalog_update_workflow)
            channel_slug = CHANNEL_ID.lstrip("@")
            post_link = f"https://t.me/{channel_slug}/{sent.message_id}"

            title = _extract_short_draft_title(draft)
            base_metadata = draft.get("metadata") or extract_bike_metadata(
                draft.get("parsed_data") or {},
                draft.get("source_text", ""),
            )
            post_meta = sync_metadata_from_caption(base_metadata, draft["caption"])
            draft["metadata"] = post_meta
            radar_stats = await notify_matching_radar_users(post_meta, title, post_link)
            radar_line = (
                f"\n📡 Вело-радар: уведомлено {radar_stats['sent']} из {radar_stats['matched']}"
                if radar_stats["matched"] > 0
                else ""
            )

            wf_icon = "✅" if wf_ok else "⚠️"
            await bot.send_message(
                chat_id=draft["chat_id"],
                text=(
                    f"✅ Пост опубликован в канале Life Ride Life!\n"
                    f"🔗 {post_link}\n"
                    f"{wf_icon} Mini App: {wf_msg}"
                    f"{radar_line}"
                ),
                disable_web_page_preview=True,
            )
        except Exception as e:
            draft["status"] = "ready"
            await bot.send_message(
                chat_id=draft["chat_id"],
                text=f"❌ Ошибка публикации в канал:\n<code>{html.escape(str(e)[:400])}</code>",
                parse_mode="HTML",
            )
        return

    if action == "queue":
        if draft.get("status") != "ready":
            await callback.answer("Этот черновик уже обработан.", show_alert=True)
            return

        if not is_supabase_configured():
            await callback.answer("Supabase не настроен", show_alert=True)
            await bot.send_message(
                chat_id=draft["chat_id"],
                text=(
                    "⚠️ Supabase не настроен: задай переменные окружения "
                    "<code>SUPABASE_URL</code> и <code>SUPABASE_KEY</code> в настройках Render."
                ),
                parse_mode="HTML",
            )
            return

        photo_file_id = (draft.get("photo_file_id") or "").strip()
        if not photo_file_id:
            await callback.answer("Не найден file_id фото в черновике.", show_alert=True)
            return

        draft["status"] = "queuing"
        await callback.answer("Добавляю пост в очередь...")

        try:
            title = _extract_short_draft_title(draft)
            base_metadata = draft.get("metadata") or extract_bike_metadata(
                draft.get("parsed_data") or {},
                draft.get("source_text", ""),
            )
            metadata = sync_metadata_from_caption(base_metadata, draft["caption"])
            draft["metadata"] = metadata
            _, slot_msk, total_pending = await asyncio.to_thread(
                enqueue_post,
                draft["chat_id"],
                photo_file_id,
                draft["caption"],
                title,
                metadata=metadata,
            )

            draft["status"] = "queued"
            _drafts.pop(draft_id, None)
            if _admin_editing_draft_id.get(ADMIN_ID) == draft_id:
                _admin_editing_draft_id.pop(ADMIN_ID, None)
            if _admin_photo_replace_draft_id.get(ADMIN_ID) == draft_id:
                _admin_photo_replace_draft_id.pop(ADMIN_ID, None)

            try:
                await bot.edit_message_reply_markup(
                    chat_id=draft["chat_id"],
                    message_id=draft["preview_message_id"],
                    reply_markup=None,
                )
            except Exception:
                pass

            await bot.send_message(
                chat_id=draft["chat_id"],
                text=(
                    f"🗓 Пост добавлен в очередь на {format_msk_slot(slot_msk)} "
                    f"(в очереди всего {total_pending})"
                ),
            )
        except Exception as e:
            draft["status"] = "ready"
            await bot.send_message(
                chat_id=draft["chat_id"],
                text=f"❌ Не удалось добавить пост в очередь:\n<code>{html.escape(str(e)[:400])}</code>",
                parse_mode="HTML",
            )
        return

    if action == "photo":
        if draft.get("status") != "ready":
            await callback.answer("Черновик уже закрыт.", show_alert=True)
            return
        _admin_photo_replace_draft_id[ADMIN_ID] = draft_id
        if _admin_editing_draft_id.get(ADMIN_ID) == draft_id:
            _admin_editing_draft_id.pop(ADMIN_ID, None)
        await callback.answer("Отправь новое фото в чат")
        await bot.send_message(
            chat_id=draft["chat_id"],
            text=(
                "🖼 Жду новое готовое фото.\n"
                "Отправь его обычным фото или файлом без сжатия — помощник сразу обновит превью как есть (без логотипа).\n"
                "• /cancel_edit — отменить ожидание."
            ),
        )
        return

    if action == "edit":
        if draft.get("status") != "ready":
            await callback.answer("Черновик уже закрыт.", show_alert=True)
            return
        _admin_editing_draft_id[ADMIN_ID] = draft_id
        if _admin_photo_replace_draft_id.get(ADMIN_ID) == draft_id:
            _admin_photo_replace_draft_id.pop(ADMIN_ID, None)
        await callback.answer("Жду новый текст или цену")
        await bot.send_message(
            chat_id=draft["chat_id"],
            text=(
                "✏️ Режим правки черновика включён.\n"
                "• Отправь новую цену (например: <code>215 000</code>) — помощник обновит цену и хэштег бюджета.\n"
                "• Или отправь полный новый текст карточки (до 1024 символов).\n"
                "• /cancel_edit — отменить правку."
            ),
            parse_mode="HTML",
        )
        return

    if action == "cancel":
        draft["status"] = "cancelled"
        _drafts.pop(draft_id, None)
        if _admin_editing_draft_id.get(ADMIN_ID) == draft_id:
            _admin_editing_draft_id.pop(ADMIN_ID, None)
        if _admin_photo_replace_draft_id.get(ADMIN_ID) == draft_id:
            _admin_photo_replace_draft_id.pop(ADMIN_ID, None)
        await callback.answer("Черновик удалён")
        try:
            await bot.delete_message(
                chat_id=draft["chat_id"],
                message_id=draft["preview_message_id"],
            )
        except Exception:
            try:
                await bot.edit_message_reply_markup(
                    chat_id=draft["chat_id"],
                    message_id=draft["preview_message_id"],
                    reply_markup=None,
                )
            except Exception:
                pass
        await bot.send_message(
            chat_id=draft["chat_id"],
            text="❌ Черновик удалён.",
        )
        return

    await callback.answer("Неизвестное действие.", show_alert=True)


@dp.inline_query()
async def inline_query_handler(query: types.InlineQuery):
    q = (query.query or "").strip().lower()

    if q.startswith("bike_"):
        raw_id = q.replace("bike_", "").strip()
        products = get_cached_products()
        bike = products.get(raw_id)

        if bike:
            title = bike.get("title", "Велосипед LifeRideLife")
            price = bike.get("price", "По запросу")
            tags = bike.get("originalTagsText", "")

            img_rel = bike.get("imgUrl", "")
            if img_rel.startswith("./"):
                photo_url = f"{BASE_IMG_URL}/{img_rel[2:]}"
            elif img_rel.startswith("http"):
                photo_url = img_rel
            else:
                photo_url = f"{BASE_IMG_URL}/{img_rel}"

            caption = (
                f"🚴 <b>{title}</b>\n"
                f"💰 <b>{price}</b>\n\n"
                f"{tags}\n\n"
                f"🟢 <i>LifeRideLife • Подбор и сопровождение</i>"
            )

            app_url = f"https://t.me/liferidelife_bot?startapp=bike_{raw_id}"
            keyboard = InlineKeyboardMarkup(
                inline_keyboard=[[
                    InlineKeyboardButton(text="🚴‍♂️ Открыть в Life Ride Life", url=app_url)
                ]]
            )

            result_photo = InlineQueryResultPhoto(
                id=f"bike_{raw_id}",
                photo_url=photo_url,
                thumbnail_url=photo_url,
                title=f"{title} ({price})",
                description=f"Отправить карточку байка: {price}",
                caption=caption,
                parse_mode="HTML",
                reply_markup=keyboard
            )

            await query.answer(
                results=[result_photo],
                cache_time=5,
                is_personal=True
            )
            return

    try:
        await query.answer(
            results=[],
            cache_time=0,
            is_personal=True,
            button=InlineQueryResultsButton(
                text="🚲 Подбор вела, размера и каталог",
                start_parameter="catalog"
            )
        )
    except Exception as e:
        print(f"[ERROR] Inline query crash: {e}")
        await query.answer([], cache_time=1, is_personal=True)


async def on_startup(bot: Bot):
    global _scheduler_task
    await bot.set_webhook(
        WEBHOOK_URL,
        allowed_updates=["message", "inline_query", "callback_query"],
        drop_pending_updates=False
    )
    print(f"Webhook установлен на: {WEBHOOK_URL}")
    if _scheduler_task is None or _scheduler_task.done():
        _scheduler_task = asyncio.create_task(_scheduled_publisher_loop())


async def on_shutdown(bot: Bot):
    global _scheduler_task
    if _scheduler_task and not _scheduler_task.done():
        _scheduler_task.cancel()
        try:
            await _scheduler_task
        except asyncio.CancelledError:
            pass
    _scheduler_task = None


# --- Безопасный HTTP API для Mini App (CORS + проверка Telegram.WebApp.initData) ---


def build_cors_headers(request: web.Request | None = None) -> dict[str, str]:
    """Формирует CORS-заголовки для каждого ответа API Mini App (OPTIONS/200/400/401/500)."""
    return {
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type, X-Telegram-Init-Data, Authorization",
        "Access-Control-Max-Age": "86400",
    }


def _api_json_response(
    payload: dict[str, Any],
    *,
    status: int = 200,
    request: web.Request | None = None,
) -> web.Response:
    return web.Response(
        text=json.dumps(payload, ensure_ascii=False),
        status=status,
        content_type="application/json",
        headers=build_cors_headers(request),
    )


def _extract_init_data_from_request(request: web.Request) -> str:
    direct = (request.headers.get("X-Telegram-Init-Data") or "").strip()
    if direct:
        return direct
    auth_header = (request.headers.get("Authorization") or "").strip()
    if auth_header.lower().startswith("tma "):
        return auth_header[4:].strip()
    return ""


def _authenticate_miniapp_request(
    request: web.Request,
) -> tuple[dict[str, Any] | None, web.Response | None]:
    """Проверяет Telegram.WebApp.initData и возвращает проверенного пользователя либо 401-ответ."""
    init_data = _extract_init_data_from_request(request)
    bot_token = TOKEN or os.getenv("BOT_TOKEN", "")
    try:
        user_info = verify_telegram_init_data(init_data, bot_token)
        return user_info, None
    except ValueError as e:
        return None, _api_json_response(
            {"ok": False, "error": str(e)},
            status=401,
            request=request,
        )


async def api_options_handler(request: web.Request) -> web.Response:
    """Обрабатывает CORS preflight OPTIONS-запросы для /api/profile*."""
    return web.Response(status=204, headers=build_cors_headers(request))


async def api_get_profile(request: web.Request) -> web.Response:
    """GET /api/profile — возвращает профиль пользователя из lrl_user_profiles или {exists: false}."""
    tg_user, err_resp = _authenticate_miniapp_request(request)
    if err_resp is not None or tg_user is None:
        return err_resp  # type: ignore[return-value]

    if not is_supabase_configured():
        return _api_json_response(
            {"ok": False, "error": "Хранилище профилей не настроено."},
            status=503,
            request=request,
        )

    try:
        profile = await asyncio.to_thread(get_user_profile, tg_user["telegram_id"])
    except Exception as e:
        return _api_json_response(
            {"ok": False, "error": f"Не удалось загрузить профиль: {e}"},
            status=502,
            request=request,
        )

    if not profile:
        return _api_json_response(
            {"ok": True, "exists": False, "profile": None},
            status=200,
            request=request,
        )
    return _api_json_response(
        {"ok": True, "exists": True, "profile": profile},
        status=200,
        request=request,
    )


async def api_save_profile(request: web.Request) -> web.Response:
    """POST /api/profile — сохраняет/обновляет профиль пользователя в lrl_user_profiles."""
    tg_user, err_resp = _authenticate_miniapp_request(request)
    if err_resp is not None or tg_user is None:
        return err_resp  # type: ignore[return-value]

    if not is_supabase_configured():
        return _api_json_response(
            {"ok": False, "error": "Хранилище профилей не настроено."},
            status=503,
            request=request,
        )

    try:
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("Ожидается JSON-объект.")
    except Exception:
        return _api_json_response(
            {"ok": False, "error": "Некорректный JSON в теле запроса."},
            status=400,
            request=request,
        )

    height_raw = body.get("height_cm")
    height_cm: int | None = None
    if height_raw not in (None, ""):
        try:
            height_cm = int(height_raw)
        except (TypeError, ValueError):
            return _api_json_response(
                {"ok": False, "error": "Поле height_cm должно быть числом."},
                status=400,
                request=request,
            )
        if not (MIN_HEIGHT_CM <= height_cm <= MAX_HEIGHT_CM):
            return _api_json_response(
                {
                    "ok": False,
                    "error": f"Рост должен быть в диапазоне от {MIN_HEIGHT_CM} до {MAX_HEIGHT_CM} см.",
                },
                status=400,
                request=request,
            )

    inseam_cm: int | None = None
    has_inseam_key = "inseam_cm" in body
    if has_inseam_key and body.get("inseam_cm") not in (None, "", 0):
        try:
            inseam_cm = int(body["inseam_cm"])
        except (TypeError, ValueError):
            return _api_json_response(
                {"ok": False, "error": "Поле inseam_cm должно быть числом."},
                status=400,
                request=request,
            )
        if not (MIN_INSEAM_CM <= inseam_cm <= MAX_INSEAM_CM):
            return _api_json_response(
                {
                    "ok": False,
                    "error": f"Инсим должен быть в диапазоне от {MIN_INSEAM_CM} до {MAX_INSEAM_CM} см.",
                },
                status=400,
                request=request,
            )

    budget_raw = body.get("budget_max")
    budget_max: int | None = None
    if budget_raw not in (None, "", 0):
        try:
            budget_max = int(budget_raw)
        except (TypeError, ValueError):
            return _api_json_response(
                {"ok": False, "error": "Поле budget_max должно быть числом или null."},
                status=400,
                request=request,
            )
        if budget_max <= 0:
            budget_max = None

    raw_bike_types = body.get("bike_types")
    bike_types = list(raw_bike_types) if isinstance(raw_bike_types, list) else []
    raw_tasks = body.get("tasks")
    tasks = list(raw_tasks) if isinstance(raw_tasks, list) else []

    profile_payload: dict[str, Any] = {
        "telegram_id": tg_user["telegram_id"],
        "username": tg_user.get("username"),
        "first_name": tg_user.get("first_name"),
        "height_cm": height_cm,
        "budget_max": budget_max,
        "bike_types": bike_types,
        "tasks": tasks,
        "only_carbon": bool(body.get("only_carbon", False)),
        "only_electronic": bool(body.get("only_electronic", False)),
        "radar_active": True,
        "is_blocked": False,
        "marketing_opt_in": bool(body.get("marketing_opt_in", True)),
    }
    if has_inseam_key:
        profile_payload["inseam_cm"] = inseam_cm
    if "surface" in body:
        profile_payload["surface"] = body.get("surface")
    if "riding_style" in body:
        profile_payload["riding_style"] = body.get("riding_style")

    try:
        saved = await asyncio.to_thread(upsert_user_profile, profile_payload)
    except Exception as e:
        return _api_json_response(
            {"ok": False, "error": f"Не удалось сохранить профиль: {e}"},
            status=502,
            request=request,
        )

    return _api_json_response(
        {"ok": True, "exists": True, "profile": saved},
        status=200,
        request=request,
    )


async def api_toggle_profile(request: web.Request) -> web.Response:
    """POST /api/profile/toggle — переключает radar_active (true / false)."""
    tg_user, err_resp = _authenticate_miniapp_request(request)
    if err_resp is not None or tg_user is None:
        return err_resp  # type: ignore[return-value]

    if not is_supabase_configured():
        return _api_json_response(
            {"ok": False, "error": "Хранилище профилей не настроено."},
            status=503,
            request=request,
        )

    try:
        existing = await asyncio.to_thread(get_user_profile, tg_user["telegram_id"])
    except Exception as e:
        return _api_json_response(
            {"ok": False, "error": f"Не удалось загрузить профиль: {e}"},
            status=502,
            request=request,
        )

    if not existing:
        return _api_json_response(
            {"ok": False, "exists": False, "error": "Профиль «Вело-радара» ещё не создан."},
            status=404,
            request=request,
        )

    explicit_state: bool | None = None
    try:
        raw_body = await request.text()
        if raw_body and raw_body.strip():
            parsed_body = json.loads(raw_body)
            if isinstance(parsed_body, dict) and "radar_active" in parsed_body:
                explicit_state = bool(parsed_body["radar_active"])
    except Exception:
        return _api_json_response(
            {"ok": False, "error": "Некорректный JSON в теле запроса."},
            status=400,
            request=request,
        )

    new_active = (not bool(existing.get("radar_active"))) if explicit_state is None else explicit_state

    try:
        updated = await asyncio.to_thread(set_radar_active, tg_user["telegram_id"], new_active)
    except Exception as e:
        return _api_json_response(
            {"ok": False, "error": f"Не удалось обновить статус радара: {e}"},
            status=502,
            request=request,
        )

    return _api_json_response(
        {
            "ok": True,
            "exists": True,
            "radar_active": new_active,
            "profile": updated or {**existing, "radar_active": new_active},
        },
        status=200,
        request=request,
    )


async def cors_api_middleware(request: web.Request, handler):
    """Гарантирует CORS-заголовки на каждый ответ (OPTIONS 204, 200, 400, 401, 500)."""
    if getattr(request, "method", "") == "OPTIONS":
        return web.Response(status=204, headers=build_cors_headers(request))

    path = getattr(request, "path", "") or ""
    is_api = path.startswith("/api/")
    try:
        resp = await handler(request)
    except Exception as exc:
        http_exc_cls = getattr(web, "HTTPException", None)
        if http_exc_cls is not None and isinstance(exc, http_exc_cls):
            for key, val in build_cors_headers(request).items():
                exc.headers[key] = val
            raise
        if is_api:
            print(f"[ERROR] Необработанная ошибка в {path}: {exc}")
            return _api_json_response(
                {"ok": False, "error": "Внутренняя ошибка сервера. Попробуйте через пару секунд."},
                status=500,
                request=request,
            )
        raise

    if is_api and getattr(resp, "headers", None) is not None:
        for key, val in build_cors_headers(request).items():
            resp.headers[key] = val
    return resp


def main():
    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)
    mw_decorator = getattr(web, "middleware", lambda fn: fn)
    app = web.Application(middlewares=[mw_decorator(cors_api_middleware)])

    async def healthcheck(request):
        return web.Response(text="Helper is alive!", status=200)

    app.router.add_get("/", healthcheck)
    app.router.add_route("OPTIONS", "/api/profile", api_options_handler)
    app.router.add_get("/api/profile", api_get_profile)
    app.router.add_post("/api/profile", api_save_profile)
    app.router.add_route("OPTIONS", "/api/profile/toggle", api_options_handler)
    app.router.add_post("/api/profile/toggle", api_toggle_profile)

    webhook_requests_handler = SimpleRequestHandler(
        dispatcher=dp,
        bot=bot,
    )
    webhook_requests_handler.register(app, path=WEBHOOK_PATH)
    setup_application(app, dp, bot=bot)

    port = int(os.environ.get("PORT", 8080))
    web.run_app(app, host="0.0.0.0", port=port)


if __name__ == "__main__":
    main()
