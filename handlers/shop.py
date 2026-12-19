import html
import logging
from urllib.parse import quote

from aiogram import Router, types, F
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.utils.keyboard import ReplyKeyboardBuilder, InlineKeyboardBuilder

from database import get_user
from keyboards import main_menu
from filters import check_text, REJECT_TEXT
from image_check import check_photo
from shop_db import save_shop, get_shop_by_owner, get_shop_by_id, delete_shop
from handlers.search import fetch_ads, send_ads, more_button, PAGE

router = Router()

CANCEL_TEXT = "❌ Bekor qilish"
SKIP_TEXT = "⏭ O'tkazib yuborish"


class ShopState(StatesGroup):
    name = State()
    description = State()
    address = State()
    photo = State()


def cancel_kb():
    b = ReplyKeyboardBuilder()
    b.button(text=CANCEL_TEXT)
    return b.as_markup(resize_keyboard=True)


def photo_kb():
    b = ReplyKeyboardBuilder()
    b.button(text=SKIP_TEXT)
    b.button(text=CANCEL_TEXT)
    b.adjust(1)
    return b.as_markup(resize_keyboard=True)


def reject_reason(text):
    """Matn taqiqlangan bo'lsa, foydalanuvchiga aytiladigan sababni qaytaradi."""
    kind = check_text(text)
    if not kind:
        return None
    return REJECT_TEXT.get(kind, "❌ Bu matn qoidalarga mos kelmaydi.")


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


async def send_card(message: types.Message, shop, text, kb=None):
    """Do'kon kartasi: rasm bo'lsa rasm bilan, bo'lmasa oddiy matn."""
    if shop.get("photo_id"):
        try:
            await message.answer_photo(
                photo=shop["photo_id"], caption=text, parse_mode="HTML", reply_markup=kb
            )
            return
        except Exception:
            logging.exception("Do'kon rasmini yuborib bo'lmadi")
    await message.answer(text, parse_mode="HTML", reply_markup=kb)


async def make_link(bot, shop_id):
    me = await bot.me()
    return f"https://t.me/{me.username}?start=shop_{shop_id}"


async def send_shop_ads(message: types.Message, shop, offset):
    ads, more = fetch_ads(" AND user_id = %s", [shop["owner_id"]], offset)
    if not ads:
        if offset == 0:
            await message.answer("Bu do'konda hozircha faol e'lonlar yo'q.")
        return
    if offset == 0:
        await message.answer("<b>📦 Do'kon e'lonlari:</b>", parse_mode="HTML")
    await send_ads(message, ads, show_shop=False)
    if more:
        await message.answer(
            "Yana e'lonlar bor 👇",
            reply_markup=more_button(f"shp_more:{shop['id']}:{offset + PAGE}"),
        )


async def show_shop(message: types.Message, shop_id: int):
    """Mijozga do'kon sahifasini va uning e'lonlarini ko'rsatadi."""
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
    await send_card(message, shop, shop_text(shop, owner), kb)
    await send_shop_ads(message, shop, 0)


def owner_kb(link, shop):
    share = f"https://t.me/share/url?url={quote(link)}&text={quote(shop['name'])}"
    b = InlineKeyboardBuilder()
    b.button(text="📤 Ulashish", url=share)
    b.button(text="✏️ Tahrirlash", callback_data="shop_edit")
    b.button(text="🗑 Do'konni o'chirish", callback_data="shop_del")
    b.adjust(1)
    return b.as_markup()


async def send_owner_view(message: types.Message, shop):
    link = await make_link(message.bot, shop["id"])
    text = (
        shop_text(shop)
        + "\n\n🔗 <b>Do'kon havolangiz:</b>\n"
        + f"<code>{link}</code>\n\n"
        + "Shu havolani Instagram, Telegram kanal yoki do'kon peshtaxtasiga qo'ying. "
        + "Mijoz bossa, do'koningiz va e'lonlaringiz ochiladi."
    )
    await send_card(message, shop, text, owner_kb(link, shop))


async def ask_name(message: types.Message, state: FSMContext, intro: str):
    await message.answer(
        f"{intro}\n\n1/4 — Do'kon nomini yozing (masalan: Telefon Olami):",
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


# E'londagi «🏪 Do'kon nomi» tugmasi bosilganda
@router.callback_query(F.data.startswith("shopv:"))
async def open_shop_from_ad(call: types.CallbackQuery):
    await call.answer()
    try:
        shop_id = int(call.data.split(":")[1])
    except ValueError:
        return
    await show_shop(call.message, shop_id)


# Do'kon e'lonlarining keyingi sahifasi
@router.callback_query(F.data.startswith("shp_more:"))
async def shop_more(call: types.CallbackQuery):
    await call.answer()
    try:
        _, shop_id, offset = call.data.split(":")
        shop = get_shop_by_id(int(shop_id))
        offset = int(offset)
    except ValueError:
        return
    if not shop:
        return
    try:
        await call.message.delete()
    except Exception:
        pass
    await send_shop_ads(call.message, shop, offset)


# Do'konni o'chirish: avval tasdiq so'raladi
@router.callback_query(F.data == "shop_del")
async def shop_del_ask(call: types.CallbackQuery):
    await call.answer()
    b = InlineKeyboardBuilder()
    b.button(text="✅ Ha, o'chirish", callback_data="shop_del_yes")
    b.button(text="↩️ Yo'q, qoldirish", callback_data="shop_del_no")
    b.adjust(1)
    await call.message.answer(
        "🗑 Do'konni o'chirasizmi?\n\n"
        "Do'kon sahifasi va havolasi o'chadi. E'lonlaringiz saqlanib qoladi.",
        reply_markup=b.as_markup(),
    )


@router.callback_query(F.data == "shop_del_yes")
async def shop_del_yes(call: types.CallbackQuery, state: FSMContext):
    await state.clear()
    ok = delete_shop(call.from_user.id)
    try:
        await call.message.delete()
    except Exception:
        pass
    await call.answer("O'chirildi" if ok else "Do'kon topilmadi")
    if ok:
        await call.message.answer(
            "🗑 Do'kon o'chirildi. Xohlasangiz, «🏪 Mening do'konim» orqali yangisini ochishingiz mumkin.",
            reply_markup=main_menu(call.from_user.id),
        )


@router.callback_query(F.data == "shop_del_no")
async def shop_del_no(call: types.CallbackQuery):
    try:
        await call.message.delete()
    except Exception:
        pass
    await call.answer("Do'kon qoldirildi")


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
    reason = reject_reason(name)
    if reason:
        await message.answer(reason)
        return
    await state.update_data(name=name)
    await message.answer("2/4 — Do'kon haqida qisqa yozing (nima sotasiz, nima bilan ajralib turasiz):")
    await state.set_state(ShopState.description)


@router.message(ShopState.description, F.text)
async def got_description(message: types.Message, state: FSMContext):
    desc = message.text.strip()
    if not 10 <= len(desc) <= 300:
        await message.answer("Tavsif 10 dan 300 tagacha belgi bo'lishi kerak. Qaytadan yozing:")
        return
    reason = reject_reason(desc)
    if reason:
        await message.answer(reason)
        return
    await state.update_data(description=desc)
    await message.answer("3/4 — Do'kon manzilini yozing (masalan: Chilonzor, 7-kvartal, Bunyodkor ko'chasi):")
    await state.set_state(ShopState.address)


@router.message(ShopState.address, F.text)
async def got_address(message: types.Message, state: FSMContext):
    addr = message.text.strip()
    if not 5 <= len(addr) <= 100:
        await message.answer("Manzil 5 dan 100 tagacha belgi bo'lishi kerak. Qaytadan yozing:")
        return
    reason = reject_reason(addr)
    if reason:
        await message.answer(reason)
        return
    await state.update_data(address=addr)
    await message.answer(
        "4/4 — Do'kon rasmini yuboring (logotip yoki peshtaxta rasmi).\n"
        "Rasm shart emas, xohlamasangiz o'tkazib yuboring.",
        reply_markup=photo_kb(),
    )
    await state.set_state(ShopState.photo)


async def finish(message: types.Message, state: FSMContext, photo_id):
    data = await state.get_data()
    try:
        save_shop(message.from_user.id, data["name"], data["description"], data["address"], photo_id)
    except Exception as e:
        logging.exception("Do'kon saqlashda xatolik")
        await message.answer(f"❌ Xatolik: {str(e)[:150]}")
        return
    await state.clear()
    await message.answer("✅ Do'koningiz tayyor!", reply_markup=main_menu(message.from_user.id))
    shop = get_shop_by_owner(message.from_user.id)
    if shop:
        await send_owner_view(message, shop)


@router.message(ShopState.photo, F.text == SKIP_TEXT)
async def photo_skip(message: types.Message, state: FSMContext):
    await finish(message, state, None)


@router.message(ShopState.photo, F.photo)
async def got_photo(message: types.Message, state: FSMContext):
    data = await state.get_data()
    photo = message.photo[-1]
    result = await check_photo(message.bot, photo, "🛠 Boshqalar", "Do'kon", data.get("name", ""))
    if result.get("verdict") == "banned":
        await message.answer("❌ Bu rasm qoidalarga mos kelmaydi. Boshqa rasm yuboring yoki o'tkazib yuboring.")
        return
    await finish(message, state, photo.file_id)


@router.message(StateFilter(ShopState))
async def shop_wrong_input(message: types.Message):
    await message.answer("Iltimos, so'ralgan ma'lumotni yuboring (rasm bosqichida rasm yoki «O'tkazib yuborish»).")
