"""Vercel kirish nuqtasi: Telegram webhook (ASGI)."""

import json
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aiogram import Bot, Dispatcher  # noqa: E402
from aiogram.types import Update  # noqa: E402

from bot import router  # noqa: E402
from dedupe import first_time  # noqa: E402

logging.basicConfig(level=logging.INFO)

_dp = Dispatcher()
_dp.include_router(router)


async def _send(send, status: int, body: bytes = b"ok") -> None:
    await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"text/plain")]})
    await send({"type": "http.response.body", "body": body})


async def _read_body(receive) -> bytes:
    body = b""
    while True:
        msg = await receive()
        body += msg.get("body", b"")
        if not msg.get("more_body"):
            return body


async def app(scope, receive, send):
    if scope["type"] != "http":
        return
    if scope["method"] != "POST":
        await _send(send, 200, b"makesong bot ishlayapti")
        return

    secret = os.getenv("WEBHOOK_SECRET", "")
    headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
    if not secret or headers.get("x-telegram-bot-api-secret-token") != secret:
        await _send(send, 403, b"forbidden")
        return

    try:
        update = Update.model_validate(json.loads(await _read_body(receive)))
    except Exception:
        await _send(send, 400, b"bad request")
        return

    if not await first_time(update.update_id):
        await _send(send, 200)  # takroriy yetkazish: e'tibor bermaymiz
        return

    bot = Bot(os.environ["TELEGRAM_BOT_TOKEN"])
    try:
        await _dp.feed_update(bot, update)
    except Exception:
        logging.exception("Update qayta ishlashda xato")
    finally:
        await bot.session.close()
    await _send(send, 200)
