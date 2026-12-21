import asyncio
import logging
import sys
import os
import http.server
import socketserver
import threading
import time
from aiogram import Bot, Dispatcher
from aiogram.types import ErrorEvent
from config import BOT_TOKEN
from database import init_db, release_expired_bans, measure_latency
from shop_db import init_shops
from ledger_db import init_ledger
from tools_db import init_tools
from maintenance import MaintenanceMiddleware
from admins import load_helpers, ADMIN_ID
from handlers import start, shop, ai_ad, add_ad, search, admin, admin_money, admin_tools, complaints, top
from image_check import enabled as image_check_enabled
from middleware import AccessMiddleware


class OkHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")

    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


def run_dummy_server():
    port = int(os.environ.get("PORT", 10000))
    with socketserver.TCPServer(("", port), OkHandler) as httpd:
        logging.info(f"Veb-server {port}-portda ishga tushdi")
        httpd.serve_forever()


async def ban_expiry_loop():
    """Har 10 daqiqada muddati tugagan bloklarni olib tashlaydi."""
    while True:
        try:
            await asyncio.to_thread(release_expired_bans)
        except Exception:
            logging.exception("Muddati tugagan bloklarni olib tashlashda xatolik")
        await asyncio.sleep(600)


async def main():
    logging.basicConfig(level=logging.INFO, stream=sys.stdout)
    threading.Thread(target=run_dummy_server, daemon=True).start()

    try:
        init_db()
        init_shops()
        init_ledger()
        init_tools()
        load_helpers()
        logging.info("Ma'lumotlar bazasi muvaffaqiyatli ulandi va sozlandi.")
        try:
            ms = await asyncio.to_thread(measure_latency)
            logging.info("Baza kechikishi: %.0f ms (bitta so'rovga)", ms)
        except Exception:
            logging.warning("Baza kechikishini o'lchab bo'lmadi")
    except Exception as e:
        logging.error(f"Ma'lumotlar bazasiga ulanishda xatolik: {e}")
        return

    if not image_check_enabled():
        logging.warning("Rasm tekshiruvi o'chiq: GROQ_API_KEY va GROQ_VISION_MODEL kerak.")

    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher()

    last_error = {"t": 0.0}

    async def on_error(event: ErrorEvent):
        """Har qanday xatoni logga yozadi va bosh adminga qisqacha yuboradi (20 soniyada bir marta)."""
        logging.error("Bot xatoligi", exc_info=event.exception)
        now = time.monotonic()
        if ADMIN_ID and now - last_error["t"] > 20:
            last_error["t"] = now
            try:
                await bot.send_message(
                    ADMIN_ID,
                    f"⚠️ Bot xatoligi:\n{type(event.exception).__name__}: {str(event.exception)[:350]}",
                )
            except Exception:
                pass
        return True

    dp.errors.register(on_error)

    dp.update.outer_middleware(MaintenanceMiddleware())
    dp.message.outer_middleware(AccessMiddleware())
    dp.callback_query.outer_middleware(AccessMiddleware())

    dp.include_router(start.router)
    dp.include_router(shop.router)
    dp.include_router(ai_ad.router)
    dp.include_router(admin.router)
    dp.include_router(admin_money.router)
    dp.include_router(admin_tools.router)
    dp.include_router(add_ad.router)
    dp.include_router(top.router)
    dp.include_router(complaints.router)
    dp.include_router(search.router)

    expiry_task = asyncio.create_task(ban_expiry_loop())  # noqa: F841 (havola saqlanadi)

    await bot.delete_webhook(drop_pending_updates=True)
    if ADMIN_ID:
        try:
            await bot.send_message(ADMIN_ID, "✅ Bot ishga tushdi (v7). 💰 Hisob va 🧰 Vositalar ulangan.")
        except Exception:
            logging.warning("Adminga ishga tushish xabarini yuborib bo'lmadi")
    logging.info("Bot ishga tushdi va ulanishni kutmoqda...")
    await dp.start_polling(bot)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logging.info("Bot to'xtatildi!")


