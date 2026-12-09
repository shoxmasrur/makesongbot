"""Telegram bot: yo'lovchi haqida bitta xabar → unga atab o'zbekcha qo'shiq (matn + audio).

Bot HOLATSIZ (stateless) ishlaydi: kerakli ma'lumot Telegram xabarlarining o'zidan olinadi
(tugma turgan xabar → u javob bergan asl xabar). Shu sababli u serverless (Vercel)
muhitida ham, oddiy polling rejimida ham bir xil ishlaydi.
"""

import asyncio
import logging
import os
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.enums import ChatAction
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    TelegramObject,
)

from singer import SingError, is_enabled as singing_enabled, sing
from song_skills import GENRES
from songwriter import Song, SongError, write_song

router = Router()
TG_LIMIT = 4000
MAX_INFO = 2000
MIN_WORDS = 3
_inflight: set[tuple[int, int, str]] = set()  # bir xil so'rovni ikki marta ishga tushirmaslik


def allowed_ids() -> set[int]:
    raw = os.getenv("ALLOWED_USER_IDS", "")
    return {int(x) for x in raw.replace(" ", "").split(",") if x.strip().isdigit()}


class AccessMiddleware(BaseMiddleware):
    """ALLOWED_USER_IDS berilgan bo'lsa, faqat shu foydalanuvchilar botdan foydalana oladi."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = getattr(event, "from_user", None)
        allow = allowed_ids()
        is_myid = isinstance(event, Message) and (event.text or "").startswith("/myid")
        if not allow or is_myid or (user and user.id in allow):
            return await handler(event, data)
        if isinstance(event, CallbackQuery):
            await event.answer("Ruxsat yo'q", show_alert=True)
        elif isinstance(event, Message):
            await event.answer(
                f"Bu bot yopiq. Ruxsat olish uchun ID raqamingizni bot egasiga yuboring: {user.id if user else '?'}"
            )
        return None


router.message.outer_middleware(AccessMiddleware())
router.callback_query.outer_middleware(AccessMiddleware())


# ---------- Klaviaturalar ----------


def kb(rows: list[list[tuple[str, str]]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=t, callback_data=d) for t, d in row] for row in rows]
    )


def genre_kb() -> InlineKeyboardMarkup:
    items = [(g["label"], f"g:{key}") for key, g in GENRES.items()]
    return kb([items[i : i + 2] for i in range(0, len(items), 2)])


def after_kb(genre: str) -> InlineKeyboardMarkup:
    rows = [[("🔁 Boshqa variant", f"again:{genre}"), ("🎶 Boshqa janr", "regenre")]]
    if singing_enabled():
        rows.insert(0, [("🎤 Qayta kuylash", f"sing:{genre}")])
    return kb(rows)


# ---------- Yordamchilar ----------


def split_text(text: str, limit: int = TG_LIMIT) -> list[str]:
    chunks, current = [], ""
    for block in text.split("\n\n"):
        candidate = f"{current}\n\n{block}" if current else block
        if len(candidate) <= limit:
            current = candidate
            continue
        if current:
            chunks.append(current)
        while len(block) > limit:
            chunks.append(block[:limit])
            block = block[limit:]
        current = block
    if current:
        chunks.append(current)
    return chunks


async def keep_typing(bot: Bot, chat_id: int, action: ChatAction = ChatAction.TYPING) -> None:
    while True:
        await bot.send_chat_action(chat_id, action)
        await asyncio.sleep(4)


def info_message(call: CallbackQuery) -> Message | None:
    """Tugma turgan xabar javob bergan asl xabar (yo'lovchi haqidagi matn)."""
    origin = getattr(call.message, "reply_to_message", None)
    return origin if origin and origin.text else None


NOT_FOUND = "Ma'lumot topilmadi, yo'lovchi haqida qaytadan yozing"

# ---------- Buyruqlar ----------

WELCOME = (
    "Salom! 🚕🎶 Yo'lovchingizga atab o'zbekcha qo'shiq yozib beraman.\n\n"
    "Hammasini BITTA xabarda yozing: ismi va u haqida bilganlaringiz "
    "(qayerda ishlaydi/o'qiydi, nimani yaxshi ko'radi, qayerga ketyapti).\n\n"
    "Masalan:\n"
    "Aziza go'zallik salonida ishlaydi, gullarni yaxshi ko'radi, "
    "hozir do'sti bilan uchrashishga ketyapti\n\n"
    "Keyingi yo'lovchi uchun shunchaki yangi xabar yozing."
)


@router.message(CommandStart())
async def start(message: Message) -> None:
    await message.answer(WELCOME)


@router.message(Command("help"))
async def help_cmd(message: Message) -> None:
    await message.answer(
        WELCOME
        + "\n\nℹ️ Qo'shiq ismni faqat eng oxirgi, eng kuchli joyda aytadi, shunda yo'lovchi "
        "o'z ismini kutilmaganda eshitib xursand bo'ladi. Yo'lovchi ma'lumotlari faqat "
        "qo'shiq yaratish uchun ishlatiladi. Familiya, telefon va manzil yozmang, "
        "yo'lovchidan avval rozilik so'rang."
    )


@router.message(Command("myid"))
async def myid(message: Message) -> None:
    await message.answer(f"Sizning Telegram ID: {message.from_user.id}")


# ---------- Asosiy oqim ----------


@router.message(F.text & ~F.text.startswith("/"))
async def got_info(message: Message) -> None:
    if len(message.text.split()) < MIN_WORDS:
        await message.reply(
            "Ism va u haqida kamida bir-ikki gap yozing 🙂\n"
            "Masalan: Aziza go'zallik salonida ishlaydi, gullarni yaxshi ko'radi"
        )
        return
    await message.reply("Qaysi janrda bo'lsin? 🎧", reply_markup=genre_kb())


@router.callback_query(F.data.startswith("g:"))
async def got_genre(call: CallbackQuery) -> None:
    genre = call.data.split(":", 1)[1]
    origin = info_message(call)
    if genre not in GENRES or origin is None:
        await call.answer(NOT_FOUND, show_alert=True)
        return
    await call.answer(GENRES[genre]["label"])
    try:
        await call.message.edit_reply_markup(reply_markup=None)  # qayta bosilmasin
    except TelegramBadRequest:
        pass
    await generate(origin, genre, previous=None)


@router.callback_query(F.data.startswith("again:"))
async def again(call: CallbackQuery) -> None:
    genre = call.data.split(":", 1)[1]
    origin = info_message(call)
    if genre not in GENRES or origin is None:
        await call.answer(NOT_FOUND, show_alert=True)
        return
    await call.answer("Yangi variant...")
    prev = call.message.text if (call.message.text or "").startswith("🎵") else None
    await generate(origin, genre, previous=prev)


@router.callback_query(F.data == "regenre")
async def regenre(call: CallbackQuery) -> None:
    origin = info_message(call)
    if origin is None:
        await call.answer(NOT_FOUND, show_alert=True)
        return
    await call.answer()
    await origin.reply("Qaysi janrda bo'lsin? 🎧", reply_markup=genre_kb())


@router.callback_query(F.data.startswith("sing:"))
async def sing_again(call: CallbackQuery) -> None:
    genre = call.data.split(":", 1)[1]
    origin = info_message(call)
    song = Song.from_text(call.message.text or "")
    if genre not in GENRES or origin is None or song is None:
        await call.answer("Qo'shiqni o'qib bo'lmadi, 🔁 Boshqa variant bosing", show_alert=True)
        return
    await call.answer()
    await deliver_audio(origin, song, genre)


async def generate(origin: Message, genre: str, previous: str | None) -> None:
    key = (origin.chat.id, origin.message_id, f"w:{genre}")
    if key in _inflight:
        return
    _inflight.add(key)
    status = await origin.reply(f"✍️ {GENRES[genre]['label']} qo'shiq yozilmoqda...")
    typing = asyncio.create_task(keep_typing(origin.bot, origin.chat.id))
    try:
        song = await write_song(info=origin.text[:MAX_INFO], genre=genre, previous=previous)
    except SongError as e:
        await status.edit_text(f"⚠️ {e}")
        await origin.reply("Qayta urinib ko'ramizmi?", reply_markup=kb([[("🔁 Qayta urinish", f"again:{genre}")]]))
        return
    except Exception:
        logging.exception("Qo'shiq yozishda kutilmagan xato")
        await status.edit_text("⚠️ Kutilmagan xato yuz berdi. Qayta urinib ko'ring.")
        return
    finally:
        typing.cancel()
        _inflight.discard(key)

    await status.delete()
    chunks = split_text(song.to_text())
    for i, chunk in enumerate(chunks):
        await origin.reply(chunk, reply_markup=after_kb(genre) if i == len(chunks) - 1 else None)
    if singing_enabled():  # tayyor qo'shiqni avtomatik audio qilib yuboramiz
        await deliver_audio(origin, song, genre)


async def deliver_audio(origin: Message, song: Song, genre: str) -> None:
    """Qo'shiqni vokal bilan kuylatib, mp3 sifatida yuboradi."""
    key = (origin.chat.id, origin.message_id, "audio")
    if key in _inflight:
        return
    _inflight.add(key)
    status = await origin.reply("🎤 Qo'shiq kuylanmoqda... (1-3 daqiqa vaqt olishi mumkin)")
    typing = asyncio.create_task(keep_typing(origin.bot, origin.chat.id, ChatAction.UPLOAD_VOICE))
    try:
        audio = await sing(song, genre)
    except SingError as e:
        await status.edit_text(f"⚠️ {e}")
        return
    except Exception:
        logging.exception("Audio yaratishda kutilmagan xato")
        await status.edit_text("⚠️ Audio yaratishda kutilmagan xato yuz berdi.")
        return
    finally:
        typing.cancel()
        _inflight.discard(key)

    await status.delete()
    safe = "".join(c for c in song.title if c.isalnum() or c in " -_")[:50].strip() or "qoshiq"
    await origin.reply_audio(
        BufferedInputFile(audio, filename=f"{safe}.mp3"),
        title=song.title,
        performer="makesong",
        caption=f"🎵 {song.title}",
    )


@router.message()
async def fallback(message: Message) -> None:
    await message.answer("Iltimos, yo'lovchi haqida matn yozing 🙂 (/help)")


@router.errors()
async def on_error(event) -> bool:
    exc = event.exception
    if isinstance(exc, TelegramBadRequest) and "query is too old" in str(exc):
        return True  # bot o'chiq paytida bosilgan eski tugma: e'tibor bermaymiz
    logging.exception("Kutilmagan xato", exc_info=exc)
    return True
