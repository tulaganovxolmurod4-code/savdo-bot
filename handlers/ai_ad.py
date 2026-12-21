import asyncio
import html
import time

from aiogram import Router, types, F
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from database import get_user
from keyboards import main_menu, ADMIN_ID
from filters import check_text, REJECT_TEXT
from moderation_ai import ai_flagged
from ai_listing import generate_listing
from handlers.add_ad import (
    ads_in_last_24h, limit_text, DAILY_LIMIT, validate_text,
    notify_banned_photo, cancel_only_kb, do_confirm,
)
from tools_db import log_event

router = Router()

CANCEL_TEXT = "❌ Bekor qilish"
COOLDOWN = 10      # soniya: bir odam ketma-ket AI so'rovini spam qilmasligi uchun
MAX_REGEN = 2      # «Qayta yozish» necha marta mumkin
_last_call = {}


class AIAd(StatesGroup):
    photo = State()
    price = State()
    confirm = State()
    edit_title = State()
    edit_desc = State()


async def check_generated(result):
    """AI yozgan matnni ham oddiy e'lon matni kabi tekshiradi. Sabab yoki None."""
    combined = f"{result['title']}. {result['description']}"
    reason = check_text(combined)
    if not reason and await ai_flagged(combined):
        reason = "ai"
    return reason


async def send_preview(message: types.Message, state: FSMContext):
    data = await state.get_data()
    text = (
        "<b>🤖 AI yozgan e'lon:</b>\n\n"
        f"📂 <b>Bo'lim:</b> {html.escape(data['category'])} → {html.escape(data.get('subcategory') or '')}\n"
        f"📌 <b>Sarlavha:</b> {html.escape(data['title'])}\n"
        f"📝 <b>Tavsif:</b> {html.escape(data['description'])}\n"
        f"💰 <b>Narx:</b> {html.escape(data['price'])}\n"
        f"📞 <b>Tel:</b> {html.escape(data.get('phone') or '')}\n\n"
        "Matnni tekshiring. Xato bo'lsa, tahrirlang yoki qayta yozdiring."
    )
    b = InlineKeyboardBuilder()
    b.button(text="✅ Ha, tasdiqlash", callback_data="confirm_ad")
    b.button(text="❌ Bekor qilish", callback_data="cancel_ad")
    b.button(text="🔥 TOP qilish va tasdiqlash", callback_data="confirm_top")
    b.button(text="🔄 Qayta yozish", callback_data="ai_regen")
    b.button(text="✏️ Sarlavha", callback_data="ai_edit_title")
    b.button(text="✏️ Tavsif", callback_data="ai_edit_desc")
    b.adjust(2, 1, 1, 2)
    await message.answer_photo(
        photo=data["photo_id"], caption=text, parse_mode="HTML", reply_markup=b.as_markup()
    )
    await state.set_state(AIAd.confirm)


@router.message(F.text == "🤖 AI bilan e'lon")
async def start_ai_ad(message: types.Message, state: FSMContext):
    await state.clear()
    uid = message.from_user.id
    if uid != ADMIN_ID:
        count, wait = await asyncio.to_thread(ads_in_last_24h, uid)
        if count >= DAILY_LIMIT:
            await message.answer(limit_text(wait), reply_markup=main_menu(uid))
            return
    await message.answer(
        "🤖 Mahsulotingiz rasmini yuboring, AI sarlavha va tavsifni o'zi yozadi.\n\n"
        "💡 Rasm bilan birga izoh yozsangiz, natija aniqroq bo'ladi "
        "(masalan: <i>iPhone 13, 128GB, yaxshi holatda</i>).",
        parse_mode="HTML",
        reply_markup=cancel_only_kb(),
    )
    await state.set_state(AIAd.photo)


@router.message(StateFilter(AIAd), F.text == CANCEL_TEXT)
async def ai_cancel(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer("E'lon berish bekor qilindi.", reply_markup=main_menu(message.from_user.id))


@router.message(AIAd.photo, F.photo)
async def got_photo(message: types.Message, state: FSMContext):
    uid = message.from_user.id
    now = time.monotonic()
    last = _last_call.get(uid)
    if last is not None and now - last < COOLDOWN:
        await message.answer("⏳ Biroz kuting va rasmni qayta yuboring.")
        return
    _last_call[uid] = now

    note = (message.caption or "").strip()[:200]
    if note:
        reason = check_text(note)
        if reason:
            await message.answer(REJECT_TEXT[reason])
            return

    sized = message.photo[-2] if len(message.photo) > 1 else message.photo[-1]
    wait_msg = await message.answer("🤖 AI rasmni ko'rib, e'lon matnini yozmoqda...")
    result = await generate_listing(message.bot, sized, note)
    try:
        await wait_msg.delete()
    except Exception:
        pass

    status = result["status"]
    if status == "banned":
        await message.answer(
            "❌ Rasmda taqiqlangan mazmun aniqlandi. Bunday rasm bilan e'lon berib bo'lmaydi."
        )
        await notify_banned_photo(message, message.photo[-1].file_id, result.get("seen"))
        return
    if status == "nothing":
        await message.answer(
            "😕 Rasmda sotiladigan narsa aniqlanmadi. Mahsulotning o'zini suratga olib yuboring."
        )
        return
    if status != "ok":
        await message.answer(
            "😕 AI hozir javob bera olmadi. Birozdan keyin urinib ko'ring yoki "
            "«➕ E'lon berish» orqali oddiy usulda e'lon bering.",
            reply_markup=main_menu(uid),
        )
        await state.clear()
        return

    reason = await check_generated(result)
    if reason:
        await message.answer(
            "❌ AI yozgan matn qoidalarga mos kelmadi. Boshqa rasm yuboring yoki "
            "«➕ E'lon berish» orqali oddiy usulda e'lon bering."
        )
        return

    await log_event("ai_ad_generated", uid)
    user = get_user(uid)
    await state.update_data(
        category=result["category"], subcategory=result["subcategory"],
        title=result["title"], description=result["description"],
        photo_id=message.photo[-1].file_id, ai_photo=sized.file_id, note=note,
        photo_flag=False, photo_seen=result.get("seen"),
        address=None, lat=None, lon=None,
        phone=(user or {}).get("phone") or "", regen=0,
    )
    await message.answer(
        "💰 Narxini yozing (masalan: <i>500$ yoki 3000000 so'm</i>).\n"
        "Narxni AI emas, o'zingiz belgilaysiz.",
        parse_mode="HTML",
        reply_markup=cancel_only_kb(),
    )
    await state.set_state(AIAd.price)


@router.message(AIAd.price, F.text)
async def got_price(message: types.Message, state: FSMContext):
    price = await validate_text(message, 40)
    if price is None:
        return
    await state.update_data(price=price)
    await message.answer("Mana, tayyor e'lon 👇", reply_markup=types.ReplyKeyboardRemove())
    await send_preview(message, state)


@router.callback_query(AIAd.confirm, F.data.in_({"confirm_ad", "confirm_top"}))
async def ai_confirm(call: types.CallbackQuery, state: FSMContext):
    await log_event("ai_ad_confirmed", call.from_user.id)
    await do_confirm(call, state, with_top=(call.data == "confirm_top"))


@router.callback_query(F.data == "ai_regen")
async def ai_regen(call: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    if not data or "ai_photo" not in data:
        await call.answer("Seans eskirgan. Qaytadan boshlang.", show_alert=True)
        return
    if int(data.get("regen") or 0) >= MAX_REGEN:
        await call.answer("Ko'p marta urinildi. Matnni «✏️» tugmalari bilan o'zgartiring.", show_alert=True)
        return
    now = time.monotonic()
    last = _last_call.get(call.from_user.id)
    if last is not None and now - last < COOLDOWN:
        await call.answer("⏳ Biroz kuting", show_alert=True)
        return
    _last_call[call.from_user.id] = now
    await call.answer()
    wait_msg = await call.message.answer("🤖 AI qayta yozmoqda...")
    result = await generate_listing(call.bot, data["ai_photo"], data.get("note") or "")
    try:
        await wait_msg.delete()
    except Exception:
        pass
    if result["status"] != "ok":
        await call.message.answer("😕 AI hozir javob bera olmadi. Hozirgi matnni tahrirlashingiz mumkin.")
        return
    if await check_generated(result):
        await call.message.answer("❌ Yangi matn qoidalarga mos kelmadi. Hozirgi matnni tahrirlang.")
        return
    try:
        await call.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await state.update_data(
        category=result["category"], subcategory=result["subcategory"],
        title=result["title"], description=result["description"],
        regen=int(data.get("regen") or 0) + 1,
    )
    await send_preview(call.message, state)


@router.callback_query(F.data == "ai_edit_title")
async def ai_edit_title(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    try:
        await call.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await call.message.answer("✏️ Yangi sarlavhani yozing:", reply_markup=cancel_only_kb())
    await state.set_state(AIAd.edit_title)


@router.callback_query(F.data == "ai_edit_desc")
async def ai_edit_desc(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    try:
        await call.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await call.message.answer("✏️ Yangi tavsifni yozing:", reply_markup=cancel_only_kb())
    await state.set_state(AIAd.edit_desc)


@router.message(AIAd.edit_title, F.text)
async def got_new_title(message: types.Message, state: FSMContext):
    title = await validate_text(message, 100, use_ai=True)
    if title is None:
        return
    await state.update_data(title=title)
    await send_preview(message, state)


@router.message(AIAd.edit_desc, F.text)
async def got_new_desc(message: types.Message, state: FSMContext):
    desc = await validate_text(message, 500, use_ai=True)
    if desc is None:
        return
    await state.update_data(description=desc)
    await send_preview(message, state)


@router.message(StateFilter(AIAd))
async def ai_wrong_input(message: types.Message):
    await message.answer(
        "Iltimos, so'ralgan narsani yuboring: rasm bosqichida rasm, narx va tahrirda matn. "
        "Tayyor e'lon tagidagi tugmalardan ham foydalaning."
    )
