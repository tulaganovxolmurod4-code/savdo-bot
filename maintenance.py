import asyncio
import logging
import time

from aiogram import BaseMiddleware

from admins import is_admin
from ledger_db import get_setting

TEXT = (
    "🛠 Botda texnik ishlar ketmoqda.\n"
    "Birozdan keyin qaytib keling. Ma'lumotlaringiz saqlanadi."
)

_state = {"on": False, "checked": 0.0}
_warned = {}


def invalidate():
    """Texnik rejim o'zgargach, darhol yangilanishi uchun."""
    _state["checked"] = 0.0


async def is_on():
    now = time.monotonic()
    if now - _state["checked"] > 5:
        try:
            _state["on"] = (await asyncio.to_thread(get_setting, "maintenance", "0")) == "1"
        except Exception:
            logging.warning("Texnik rejim holatini o'qib bo'lmadi")
        _state["checked"] = now
    return _state["on"]


class MaintenanceMiddleware(BaseMiddleware):
    """Texnik rejim yoqilganda oddiy foydalanuvchilarni to'xtatadi, adminlar ishlayveradi."""

    async def __call__(self, handler, event, data):
        user = data.get("event_from_user")
        if user is None:
            msg = getattr(event, "message", None) or getattr(event, "callback_query", None)
            user = getattr(msg, "from_user", None)
        if user is not None and await is_on() and not is_admin(user.id):
            try:
                cq = getattr(event, "callback_query", None)
                msg = getattr(event, "message", None)
                if cq is not None:
                    await cq.answer(TEXT, show_alert=True)
                elif msg is not None:
                    now = time.monotonic()
                    last = _warned.get(user.id)
                    if last is None or now - last > 30:
                        _warned[user.id] = now
                        await msg.answer(TEXT)
            except Exception:
                logging.warning("Texnik rejim xabarini yuborib bo'lmadi")
            return None
        return await handler(event, data)
