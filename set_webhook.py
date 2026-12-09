"""Webhook'ni o'rnatish/o'chirish.

  python set_webhook.py https://<loyiha>.vercel.app/api/index   # o'rnatish
  python set_webhook.py --delete                                  # o'chirish (polling uchun)
"""

import asyncio
import os
import sys

from dotenv import load_dotenv

load_dotenv()

from aiogram import Bot  # noqa: E402


async def main() -> None:
    bot = Bot(os.environ["TELEGRAM_BOT_TOKEN"])
    try:
        if sys.argv[1:] == ["--delete"]:
            await bot.delete_webhook(drop_pending_updates=True)
            print("Webhook o'chirildi.")
            return
        if len(sys.argv) != 2 or not sys.argv[1].startswith("https://"):
            raise SystemExit(__doc__)
        secret = os.environ["WEBHOOK_SECRET"]
        await bot.set_webhook(
            sys.argv[1],
            secret_token=secret,
            allowed_updates=["message", "callback_query"],
            drop_pending_updates=True,
        )
        print(await bot.get_webhook_info())
    finally:
        await bot.session.close()


asyncio.run(main())
