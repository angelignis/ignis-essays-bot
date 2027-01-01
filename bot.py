import asyncio
import logging
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, Message, Update
from aiohttp import web
from dotenv import load_dotenv

load_dotenv()

ROOT = Path(__file__).resolve().parents[1]
ASSETS_DIR = Path(__file__).with_name("assets")
DB_PATH = Path(os.getenv("DB_PATH", str(Path(__file__).with_name("ignis.sqlite3"))))
PRIVACY_URL = os.getenv("PRIVACY_URL", "").strip()
ESSAY_RU = Path(os.getenv("ESSAY_RU", str(ASSETS_DIR / "ZHERTVA_ignis_essay_01.pdf")))
ESSAY_EN = Path(os.getenv("ESSAY_EN", str(ASSETS_DIR / "ZHERTVA_ignis_essay_01_en.pdf")))
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
PUBLIC_URL = (os.getenv("PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").strip().rstrip("/")
WEBHOOK_PATH = os.getenv("WEBHOOK_PATH", "/telegram/webhook").strip() or "/telegram/webhook"
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "").strip()

router = Router()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def db() -> sqlite3.Connection:
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def init_db() -> None:
    with db() as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS subscribers (
                telegram_id INTEGER PRIMARY KEY,
                language TEXT NOT NULL DEFAULT 'ru',
                source TEXT NOT NULL DEFAULT 'organic',
                material_consent_at TEXT,
                future_issues_opt_in INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )


def upsert_user(telegram_id: int, language: str | None = None, source: str | None = None) -> None:
    stamp = now_iso()
    with db() as connection:
        connection.execute(
            """
            INSERT INTO subscribers (telegram_id, language, source, created_at, updated_at)
            VALUES (?, COALESCE(?, 'ru'), COALESCE(?, 'organic'), ?, ?)
            ON CONFLICT(telegram_id) DO UPDATE SET
                language = COALESCE(excluded.language, subscribers.language),
                source = COALESCE(excluded.source, subscribers.source),
                updated_at = excluded.updated_at
            """,
            (telegram_id, language, source, stamp, stamp),
        )


def set_language(telegram_id: int, language: str) -> None:
    with db() as connection:
        connection.execute(
            "UPDATE subscribers SET language = ?, updated_at = ? WHERE telegram_id = ?",
            (language, now_iso(), telegram_id),
        )


def set_material_consent(telegram_id: int) -> None:
    stamp = now_iso()
    with db() as connection:
        connection.execute(
            "UPDATE subscribers SET material_consent_at = ?, updated_at = ? WHERE telegram_id = ?",
            (stamp, stamp, telegram_id),
        )


def set_future_opt_in(telegram_id: int, enabled: bool) -> None:
    with db() as connection:
        connection.execute(
            "UPDATE subscribers SET future_issues_opt_in = ?, updated_at = ? WHERE telegram_id = ?",
            (int(enabled), now_iso(), telegram_id),
        )


def delete_user(telegram_id: int) -> None:
    with db() as connection:
        connection.execute("DELETE FROM subscribers WHERE telegram_id = ?", (telegram_id,))


def user_language(telegram_id: int) -> str:
    with db() as connection:
        row = connection.execute(
            "SELECT language FROM subscribers WHERE telegram_id = ?", (telegram_id,)
        ).fetchone()
    return row["language"] if row and row["language"] in {"ru", "en"} else "ru"


def privacy_button(language: str = "ru") -> InlineKeyboardMarkup:
    label = "Privacy policy" if language == "en" else "Политика обработки данных"
    if PRIVACY_URL:
        return InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text=label, url=PRIVACY_URL)]]
        )
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(
            text="Privacy policy will be added before launch"
            if language == "en" else "Политика будет опубликована перед запуском",
            callback_data="privacy_pending",
        )]]
    )


def language_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Русский", callback_data="lang:ru"),
                InlineKeyboardButton(text="English", callback_data="lang:en"),
            ]
        ]
    )


def consent_keyboard(language: str = "ru") -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(
        text="I agree and get the essay" if language == "en" else "Согласна и получить эссе",
        callback_data="consent:material",
    )]]
    if PRIVACY_URL:
        rows.append([InlineKeyboardButton(
            text="Privacy policy" if language == "en" else "Политика обработки данных",
            url=PRIVACY_URL,
        )])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def future_keyboard(language: str) -> InlineKeyboardMarkup:
    yes = "Да, присылать новые" if language == "ru" else "Yes, send future issues"
    only = "Только этот выпуск" if language == "ru" else "Only this issue"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=yes, callback_data="future:yes")],
            [InlineKeyboardButton(text=only, callback_data="future:no")],
        ]
    )


def language_text(language: str) -> str:
    if language == "en":
        return (
            "Before receiving the essay, please read the privacy policy.\n\n"
            "By pressing the button below, you consent to processing your Telegram ID "
            "only to deliver the requested material and operate this bot."
        )
    return (
        "Перед получением эссе ознакомься с политикой обработки данных.\n\n"
        "Нажимая кнопку ниже, ты соглашаешься на обработку Telegram ID только для "
        "отправки выбранного материала и технической работы бота."
    )


@router.message(CommandStart())
async def start(message: Message) -> None:
    argument = (message.text or "").split(maxsplit=1)
    source = argument[1][:80] if len(argument) == 2 else "organic"
    upsert_user(message.from_user.id, source=source)
    await message.answer("Выбери язык / Choose a language:", reply_markup=language_keyboard())


@router.callback_query(F.data.startswith("lang:"))
async def choose_language(callback: CallbackQuery) -> None:
    language = callback.data.split(":", 1)[1]
    set_language(callback.from_user.id, language)
    await callback.message.edit_text(language_text(language), reply_markup=consent_keyboard(language))
    await callback.answer()


@router.callback_query(F.data == "privacy_pending")
async def privacy_pending(callback: CallbackQuery) -> None:
    language = user_language(callback.from_user.id)
    await callback.answer(
        "The policy link will be added before the bot is launched."
        if language == "en" else "Ссылка на документ будет добавлена до публикации бота.",
        show_alert=True,
    )


@router.callback_query(F.data == "consent:material")
async def give_material_consent(callback: CallbackQuery) -> None:
    set_material_consent(callback.from_user.id)
    with db() as connection:
        row = connection.execute(
            "SELECT language FROM subscribers WHERE telegram_id = ?", (callback.from_user.id,)
        ).fetchone()
    language = row["language"] if row else "ru"
    essay = ESSAY_EN if language == "en" else ESSAY_RU
    if not essay.exists():
        await callback.message.answer(
            "Английская версия ещё готовится. Согласие сохранено, я сообщу, когда она появится."
            if language == "en"
            else "Файл пока не найден. Согласие сохранено; материал будет добавлен перед запуском."
        )
    else:
        caption = "IGNIS · Essay 01: Sacrifice" if language == "en" else "IGNIS · Эссе 01: «Жертва»"
        await callback.message.answer_document(FSInputFile(str(essay)), caption=caption)
    question = (
        "Would you like to receive future IGNIS issues?"
        if language == "en"
        else "Хочешь получать следующие выпуски Ignis?"
    )
    await callback.message.answer(question, reply_markup=future_keyboard(language))
    await callback.answer()


@router.callback_query(F.data.startswith("future:"))
async def future_consent(callback: CallbackQuery) -> None:
    enabled = callback.data == "future:yes"
    set_future_opt_in(callback.from_user.id, enabled)
    with db() as connection:
        row = connection.execute(
            "SELECT language FROM subscribers WHERE telegram_id = ?", (callback.from_user.id,)
        ).fetchone()
    language = row["language"] if row else "ru"
    if enabled:
        text = "Готово. Буду присылать следующие выпуски Ignis." if language == "ru" else "Done. I will send future IGNIS issues."
    else:
        text = "Хорошо. Этот выпуск останется единственным." if language == "ru" else "Okay. You will receive only this issue."
    await callback.message.edit_text(text)
    await callback.answer()


@router.message(Command("stop"))
async def stop(message: Message) -> None:
    set_future_opt_in(message.from_user.id, False)
    language = user_language(message.from_user.id)
    await message.answer(
        "Future issues are disabled. Your delivery data remains stored."
        if language == "en" else "Рассылка отключена. Данные для получения материалов сохранены."
    )


@router.message(Command("delete"))
async def delete(message: Message) -> None:
    language = user_language(message.from_user.id)
    delete_user(message.from_user.id)
    await message.answer(
        "Your data has been deleted from the bot's database."
        if language == "en" else "Твои данные удалены из базы бота."
    )


@router.message(Command("privacy"))
async def privacy(message: Message) -> None:
    language = user_language(message.from_user.id)
    if PRIVACY_URL:
        await message.answer(
            "Privacy policy:" if language == "en" else "Политика обработки данных:",
            reply_markup=privacy_button(language),
        )
    else:
        await message.answer(
            "The policy link will be added before the bot is launched."
            if language == "en" else "Ссылка на политику будет добавлена перед публикацией бота."
        )


async def health(_: web.Request) -> web.Response:
    return web.json_response({"ok": True, "service": "ignis-essays-bot"})


async def webhook(request: web.Request) -> web.Response:
    if WEBHOOK_SECRET and request.headers.get("X-Telegram-Bot-Api-Secret-Token") != WEBHOOK_SECRET:
        return web.Response(status=403, text="forbidden")

    bot: Bot = request.app["bot"]
    dispatcher: Dispatcher = request.app["dispatcher"]
    payload = await request.json()
    update = Update.model_validate(payload, context={"bot": bot})
    await dispatcher.feed_update(bot, update)
    return web.json_response({"ok": True})


async def main() -> None:
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is not set")
    if not PUBLIC_URL:
        raise RuntimeError("PUBLIC_URL or RENDER_EXTERNAL_URL is not set")

    init_db()
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dispatcher = Dispatcher()
    dispatcher.include_router(router)
    logging.basicConfig(level=logging.INFO)

    webhook_url = f"{PUBLIC_URL}{WEBHOOK_PATH}"
    await bot.set_webhook(
        webhook_url,
        secret_token=WEBHOOK_SECRET or None,
        drop_pending_updates=True,
        allowed_updates=dispatcher.resolve_used_update_types(),
    )

    app = web.Application()
    app["bot"] = bot
    app["dispatcher"] = dispatcher
    app.router.add_get("/health", health)
    app.router.add_post(WEBHOOK_PATH, webhook)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", int(os.getenv("PORT", "10000")))
    await site.start()
    logging.info("IGNIS webhook is listening on %s", webhook_url)

    try:
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
