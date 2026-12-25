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

TOKEN = os.getenv("BOT_TOKEN")
WEBHOOK_HOST = os.getenv("RENDER_EXTERNAL_URL", "https://liferidelife.onrender.com")
WEBHOOK_PATH = "/webhook"
WEBHOOK_URL = f"{WEBHOOK_HOST}{WEBHOOK_PATH}"
CHANNEL_ID = os.getenv("CHANNEL_ID", "@LifeRideLife")

PRODUCTS_URL = "https://jora71441-design.github.io/LifeRideLife/products.json"
BASE_IMG_URL = "https://jora71441-design.github.io/LifeRideLife"
CHANNEL_CTA_TEXT = "🚲 Подобрать вариант под себя"
CHANNEL_CTA_URL = "https://t.me/liferidelife_bot/app?startapp=filter"

ALBUM_BUFFER_DELAY = 2.0
MAX_DRAFTS_IN_MEMORY = 20
IMAGE_DOC_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp")
SCHEDULER_INTERVAL_SECONDS = 60

_catalog_cache = {"timestamp": 0, "items": {}}
_album_buffers: dict[str, dict[str, Any]] = {}
_drafts: dict[str, dict[str, Any]] = {}
_admin_editing_draft_id: dict[int, str] = {}
_admin_photo_replace_draft_id: dict[int, str] = {}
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


bot = Bot(token=TOKEN)
dp = Dispatcher()


@dp.message(Command("ping", "start"))
async def cmd_ping(message: types.Message):
    if message.from_user and message.from_user.id == ADMIN_ID:
        await message.answer(
            "🟢 Помощник Life Ride Life на связи.\n"
            "• Перешли пост или альбом с велосипедом (OpenCycle) — подготовлю карточку для канала, затем можно сразу прислать готовое фото на замену.\n"
            "• /queue — очередь отложенных публикаций.\n"
            "• Отправь файл документом — залью в репозиторий GitHub.\n"
            "• Отправь /test_calc — протестировать микровиджет давления (Bot API 10.4)."
        )
    else:
        await message.answer(
            "👋 Привет! Нажми кнопку «Каталог» ниже, чтобы подобрать велосипед или комплектующие в Life Ride Life.\n"
            "• /calc — калькулятор давления в шинах"
        )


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
    """Обрабатывает ответ администратора в режиме «✏️ Править текст/цену»."""
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    if _is_forwarded_message(message):
        return

    raw_text = (message.text or "").strip()
    if not raw_text or raw_text.startswith("/"):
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
            wf_icon = "✅" if wf_ok else "⚠️"
            try:
                await bot.send_message(
                    chat_id=admin_chat_id,
                    text=(
                        f"✅ Отложенный пост опубликован в канале Life Ride Life!\n"
                        f"🚲 {html.escape(title)}\n"
                        f"🔗 {post_link}\n"
                        f"{wf_icon} Mini App: {html.escape(wf_msg)}"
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
            wf_icon = "✅" if wf_ok else "⚠️"
            await bot.send_message(
                chat_id=draft["chat_id"],
                text=(
                    f"✅ Пост опубликован в канале Life Ride Life!\n"
                    f"🔗 {post_link}\n"
                    f"{wf_icon} Mini App: {wf_msg}"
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


def main():
    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)
    app = web.Application()

    async def healthcheck(request):
        return web.Response(text="Bot is alive!", status=200)

    app.router.add_get("/", healthcheck)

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
