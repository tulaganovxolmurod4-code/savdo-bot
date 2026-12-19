import html
import logging
import re
from urllib.parse import quote

from aiogram import Router, types, F
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.utils.keyboard import ReplyKeyboardBuilder, InlineKeyboardBuilder

from database import get_user
from keyboards import main_menu
from shop_db import save_shop, get_shop_by_owner, get_shop_by_id

router = Router()

CANCEL_TEXT = "❌ Bekor qilish"

# Vaqtincha oddiy tekshiruv: havola, @username va sayt nomlarini taqiqlaydi.
# Keyin filters.py ga ulaymiz.
BAD_RE = re.compile(
    r"(https?://|www\.|t\.me|telegram\.me|@\w{3,}|\b[\w-]+\.(com|uz|ru|org|net|me|io|ly)\b)",
    re.I,
)


class ShopState(StatesGroup):
    name = State()
    description = State()
    address = State()


def cancel_kb():
    b = ReplyKeyboardBuilder()
    b.button(text=CANCEL_TEXT)
    return b.as_markup(resize_keyboard=True)


def shop_text(shop, owner=None):
    title = f"🏪 <b>{html.escape(shop['name'])}</b>"
    if shop.get("verified"):
        title += " ✅"
    lines = [title, "", html.escape(shop.get("description") or "")]
    if shop.get("address"):
        lines += ["", f"📍 {html.escape(shop['address'])}"]
    if owner and owner.get("phone"):
        lines.append(f"📞 {html.escape(owner['phone'])}")
    return "\n".join(lines)


async def make_link(bot, shop_id):
    me = await bot.me()
    return f"https://t.me/{me.username}?start=shop_{shop_id}"


async def show_shop(message: types.Message, shop_id: int):
    """Mijozga do'kon sahifasini ko'rsatadi (start.py shuni chaqiradi)."""
    shop = get_shop_by_id(shop_id)
    if not shop:
        await message.answer("😕 Bu do'kon topilmadi.")
        return
    owner = get_user(shop["owner_id"])
    kb = None
    if owner and owner.get("username"):
        b = InlineKeyboardBuilder()
        b.button(text="💬 Sotuvchiga yozish", url=f"https://t.me/{owner['username']}")
        kb = b.as_markup()
    await message.answer(shop_text(shop, owner), parse_mode="HTML", reply_markup=kb)


async def send_owner_view(message: types.Message, shop):
    link = await make_link(message.bot, shop["id"])
    text = (
        shop_text(shop)
        + "\n\n🔗 <b>Do'kon havolangiz:</b>\n"
        + f"<code>{link}</code>\n\n"
        + "Shu havolani Instagram, Telegram kanal yoki do'kon peshtaxtasiga qo'ying. "
        + "Mijoz bossa, do'koningiz sahifasi ochiladi."
    )
    share = f"https://t.me/share/url?url={quote(link)}&text={quote(shop['name'])}"
    b = InlineKeyboardBuilder()
    b.button(text="📤 Ulashish", url=share)
    b.button(text="✏️ Tahrirlash", callback_data="shop_edit")
    b.adjust(1)
    await message.answer(text, parse_mode="HTML", reply_markup=b.as_markup())


async def ask_name(message: types.Message, state: FSMContext, intro: str):
    await message.answer(
        f"{intro}\n\n1/3 — Do'kon nomini yozing (masalan: Telefon Olami):",
        reply_markup=cancel_kb(),
    )
    await state.set_state(ShopState.name)


@router.message(F.text == "🏪 Mening do'konim")
async def my_shop(message: types.Message, state: FSMContext):
    await state.clear()
    shop = get_shop_by_owner(message.from_user.id)
    if shop:
        await send_owner_view(message, shop)
        return
    await ask_name(message, state, "🏪 Do'kon ochamiz! Bu bepul.")


@router.callback_query(F.data == "shop_edit")
async def shop_edit(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    await state.clear()
    await ask_name(call.message, state, "✏️ Ma'lumotlarni qaytadan kiritamiz.")


@router.message(StateFilter(ShopState), F.text == CANCEL_TEXT)
async def shop_cancel(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer("Bekor qilindi.", reply_markup=main_menu(message.from_user.id))


@router.message(ShopState.name, F.text)
async def got_name(message: types.Message, state: FSMContext):
    name = message.text.strip()
    if not 2 <= len(name) <= 40:
        await message.answer("Nom 2 dan 40 tagacha belgi bo'lishi kerak. Qaytadan yozing:")
        return
    if BAD_RE.search(name):
        await message.answer("❌ Nomda havola yoki @username bo'lmasligi kerak. Qaytadan yozing:")
        return
    await state.update_data(name=name)
    await message.answer("2/3 — Do'kon haqida qisqa yozing (nima sotasiz, nima bilan ajralib turasiz):")
    await state.set_state(ShopState.description)


@router.message(ShopState.description, F.text)
async def got_description(message: types.Message, state: FSMContext):
    desc = message.text.strip()
    if not 10 <= len(desc) <= 300:
        await message.answer("Tavsif 10 dan 300 tagacha belgi bo'lishi kerak. Qaytadan yozing:")
        return
    if BAD_RE.search(desc):
        await message.answer("❌ Tavsifda havola yoki @username bo'lmasligi kerak. Qaytadan yozing:")
        return
    await state.update_data(description=desc)
    await message.answer("3/3 — Do'kon manzilini yozing (masalan: Chilonzor, 7-kvartal, Bunyodkor ko'chasi):")
    await state.set_state(ShopState.address)


@router.message(ShopState.address, F.text)
async def got_address(message: types.Message, state: FSMContext):
    addr = message.text.strip()
    if not 5 <= len(addr) <= 100:
        await message.answer("Manzil 5 dan 100 tagacha belgi bo'lishi kerak. Qaytadan yozing:")
        return
    if BAD_RE.search(addr):
        await message.answer("❌ Manzilda havola yoki @username bo'lmasligi kerak. Qaytadan yozing:")
        return
    data = await state.get_data()
    try:
        save_shop(message.from_user.id, data["name"], data["description"], addr)
    except Exception as e:
        logging.exception("Do'kon saqlashda xatolik")
        await message.answer(f"❌ Xatolik: {str(e)[:150]}")
        return
    await state.clear()
    await message.answer("✅ Do'koningiz tayyor!", reply_markup=main_menu(message.from_user.id))
    shop = get_shop_by_owner(message.from_user.id)
    if shop:
        await send_owner_view(message, shop)


@router.message(StateFilter(ShopState))
async def shop_not_text(message: types.Message):
    await message.answer("Iltimos, matn yozing.")
