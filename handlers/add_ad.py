import asyncio
import html
import logging
import time
from aiogram import Router, types, F
from aiogram.fsm.context import FSMContext
from aiogram.utils.keyboard import ReplyKeyboardBuilder, InlineKeyboardBuilder
from states import AddAdState
from database import get_connection, get_user
from keyboards import main_menu, ADMIN_ID
from categories import CATEGORIES, CAT_NAMES
from filters import check_text, REJECT_TEXT
from moderation_ai import ai_flagged
from image_check import check_photo
from admins import notify_ids
from settings import IMAGE_MAX_ATTEMPTS
from handlers.top import package_kb, package_text
from tools_db import log_event

router = Router()

STAY_TEXT = "📍 Shu joylashuvda qolaman"
RETRY_TEXT = "🔄 Qayta kiritaman"
SKIP_LOC_TEXT = "⏭ Joylashuvsiz (faqat manzil)"
SHOW_TEXT = "✅ Ha, ko'rsataman"
NOSHOW_TEXT = "⏭ Ko'rsatmayman"

DAILY_LIMIT = 5  # 24 soat ichida eng ko'pi bilan nechta e'lon


def ads_in_last_24h(user_id):
    """(nechta e'lon, limit ochilishiga necha soniya qolgan) qaytaradi."""
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT COUNT(*), "
            "EXTRACT(EPOCH FROM (MIN(created_at) + INTERVAL '24 hours' - NOW())) "
            "FROM ads WHERE user_id = %s AND created_at > NOW() - INTERVAL '24 hours';",
            (user_id,),
        )
        count, wait = cur.fetchone()
        return int(count or 0), max(int(wait or 0), 0)
    finally:
        cur.close()
        conn.close()


def limit_text(wait_seconds):
    hours, rest = divmod(wait_seconds, 3600)
    minutes = rest // 60
    return (
        f"❌ 24 soat ichida {DAILY_LIMIT} tadan ortiq e'lon berib bo'lmaydi.\n"
        f"Yangi e'lonni taxminan {hours} soat {minutes} daqiqadan keyin bera olasiz."
    )


_last_alert = {}  # user_id -> oxirgi ogohlantirish vaqti (adminni spamdan saqlaydi)


async def notify_admin(message, reason, text):
    """Taqiqlangan e'lon yozishga urinish bo'lsa, adminga xabar beradi (daqiqada bir marta)."""
    if not ADMIN_ID:
        return
    user = message.from_user
    now = time.monotonic()
    last = _last_alert.get(user.id)
    if last is not None and now - last < 60:
        return
    _last_alert[user.id] = now
    try:
        await message.bot.send_message(
            ADMIN_ID,
            f"⚠️ Taqiqlangan e'lon urinishi ({reason})\n"
            f"👤 {html.escape(user.full_name)} (ID: <code>{user.id}</code>)\n\n"
            f"{html.escape(text[:300])}",
            parse_mode="HTML",
        )
    except Exception:
        pass


async def validate_text(message, max_len, use_ai=False):
    """Matnni tekshiradi. To'g'ri bo'lsa matnni qaytaradi, aks holda xabar yuborib None qaytaradi."""
    text = (message.text or "").strip()
    if not text:
        await message.answer("Iltimos, matn yuboring.")
        return None
    reason = check_text(text)
    if not reason and use_ai and await ai_flagged(text):
        reason = "ai"
    if reason:
        await message.answer(REJECT_TEXT[reason])
        if reason not in ("link", "profanity"):
            await notify_admin(message, reason, text)
        return None
    if len(text) > max_len:
        await message.answer(f"Matn juda uzun. {max_len} belgidan oshmasin.")
        return None
    return text


async def notify_banned_photo(message, photo_id, seen):
    """Taqiqlangan mazmunli rasm yuklashga urinish: adminlarga rasm bilan xabar (daqiqada bir marta)."""
    user = message.from_user
    await log_event("photo_banned", user.id)
    now = time.monotonic()
    last = _last_alert.get(user.id)
    if last is not None and now - last < 60:
        return
    _last_alert[user.id] = now
    text = (
        "⚠️ Taqiqlangan mazmunli rasm yuklashga urinish\n"
        f"👤 {html.escape(user.full_name)} (ID: <code>{user.id}</code>)\n"
        f"Rasmda: {html.escape(seen or '-')}"
    )
    for admin_id in notify_ids():
        try:
            await message.bot.send_photo(admin_id, photo_id, caption=text, parse_mode="HTML")
        except Exception:
            pass


async def notify_flagged_photo(bot, ad_id, user, title, sub, seen, photo_id):
    """Bo'limga mos kelmagan, lekin urinishlardan keyin qabul qilingan rasm: adminlar ko'rib chiqadi."""
    text = (
        "⚠️ <b>Rasm tekshiruvdan o'tmadi</b> (qo'lda ko'ring)\n"
        f"📦 E'lon: <b>{html.escape(title or '')}</b> ({html.escape(sub or '')})\n"
        f"🖼 Rasmda: {html.escape(seen or '-')}\n"
        f"👤 {html.escape(user.full_name)} (ID: <code>{user.id}</code>)"
    )
    kb = InlineKeyboardBuilder()
    kb.button(text="🗑 E'lonni o'chirish", callback_data=f"adm:rdel:{ad_id}")
    kb.button(text="✅ Rasm to'g'ri", callback_data=f"adm:imgok:{ad_id}")
    kb.adjust(1)
    for admin_id in notify_ids():
        try:
            await bot.send_photo(admin_id, photo_id, caption=text, parse_mode="HTML", reply_markup=kb.as_markup())
        except Exception:
            pass


def category_kb():
    b = ReplyKeyboardBuilder()
    for i in range(0, len(CAT_NAMES), 2):
        b.row(*[types.KeyboardButton(text=n) for n in CAT_NAMES[i:i + 2]])
    b.row(types.KeyboardButton(text="❌ Bekor qilish"))
    return b.as_markup(resize_keyboard=True)


def sub_choice_kb(category):
    b = ReplyKeyboardBuilder()
    for name in CATEGORIES.get(category, []):
        b.button(text=name)
    b.adjust(2)
    b.row(types.KeyboardButton(text="❌ Bekor qilish"))
    return b.as_markup(resize_keyboard=True)


def addr_choice_kb():
    b = ReplyKeyboardBuilder()
    b.button(text=SHOW_TEXT)
    b.button(text=NOSHOW_TEXT)
    b.button(text="❌ Bekor qilish")
    b.adjust(1)
    return b.as_markup(resize_keyboard=True)


def cancel_only_kb():
    b = ReplyKeyboardBuilder()
    b.button(text="❌ Bekor qilish")
    return b.as_markup(resize_keyboard=True)


def loc_choice_kb():
    b = ReplyKeyboardBuilder()
    b.button(text=STAY_TEXT)
    b.button(text=RETRY_TEXT)
    b.button(text=SKIP_LOC_TEXT)
    b.button(text="❌ Bekor qilish")
    b.adjust(1)
    return b.as_markup(resize_keyboard=True)


def loc_new_kb():
    b = ReplyKeyboardBuilder()
    b.add(types.KeyboardButton(text="📍 Joylashuvni yuborish", request_location=True))
    b.add(types.KeyboardButton(text=SKIP_LOC_TEXT))
    b.add(types.KeyboardButton(text="❌ Bekor qilish"))
    b.adjust(1)
    return b.as_markup(resize_keyboard=True)


LOC_WARNING = (
    "⚠️ Joylashuv e'londa hamma uchun xaritada ko'rinadi. "
    "Uyingizdan emas, do'kon yoki uchrashuv joyidan yuboring."
)


@router.message(F.text == "➕ E'lon berish")
async def start_add_ad(message: types.Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        count, wait = await asyncio.to_thread(ads_in_last_24h, message.from_user.id)
        if count >= DAILY_LIMIT:
            await state.clear()
            await message.answer(limit_text(wait), reply_markup=main_menu(message.from_user.id))
            return
    await message.answer(
        "E'lon berish uchun quyidagi kategoriyalardan birini tanlang:",
        reply_markup=category_kb(),
    )
    await state.set_state(AddAdState.category)


@router.message(F.text == "❌ Bekor qilish")
async def cancel_handler(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer("E'lon berish bekor qilindi.", reply_markup=main_menu(message.from_user.id))


@router.message(AddAdState.category)
async def process_category(message: types.Message, state: FSMContext):
    if message.text not in CATEGORIES:
        await message.answer("Iltimos, kategoriyani tugmalardan tanlang.", reply_markup=category_kb())
        return
    await state.update_data(category=message.text)
    await message.answer(
        f"{message.text}\nEndi bo'limni tanlang:",
        reply_markup=sub_choice_kb(message.text),
    )
    await state.set_state(AddAdState.subcategory)


@router.message(AddAdState.subcategory)
async def process_subcategory(message: types.Message, state: FSMContext):
    data = await state.get_data()
    category = data.get("category")
    if message.text not in CATEGORIES.get(category, []):
        await message.answer("Iltimos, bo'limni tugmalardan tanlang.", reply_markup=sub_choice_kb(category))
        return
    await state.update_data(subcategory=message.text)
    await message.answer(
        "E'lon sarlavhasini kiriting (masalan: <i>Iphone 13 Pro Max holati yaxshi</i>):",
        parse_mode="HTML",
        reply_markup=types.ReplyKeyboardRemove(),
    )
    await state.set_state(AddAdState.title)


@router.message(AddAdState.title)
async def process_title(message: types.Message, state: FSMContext):
    title = await validate_text(message, 100, use_ai=True)
    if title is None:
        return
    await state.update_data(title=title)
    await message.answer("Mahsulot yoki xizmat haqida batafsil ma'lumot (tavsif) kiriting:")
    await state.set_state(AddAdState.description)


@router.message(AddAdState.description)
async def process_description(message: types.Message, state: FSMContext):
    description = await validate_text(message, 500, use_ai=True)
    if description is None:
        return
    await state.update_data(description=description)
    await message.answer("Narxini kiriting (masalan: <i>500$ yoki 3000000 so'm</i>):", parse_mode="HTML")
    await state.set_state(AddAdState.price)


@router.message(AddAdState.price)
async def process_price(message: types.Message, state: FSMContext):
    price = await validate_text(message, 40)
    if price is None:
        return
    await state.update_data(price=price)
    await message.answer(
        "📍 Manzil va joylashuvni ko'rsatasizmi?\n\n"
        "Do'koningiz yoki uchrashuv joyingiz bo'lsa, mijozlar uni e'londa xaritada ko'radi. "
        "Bu majburiy emas: bitta narsa sotayotgan bo'lsangiz, «Ko'rsatmayman» ni tanlang.",
        reply_markup=addr_choice_kb(),
    )
    await state.set_state(AddAdState.addr_choice)


@router.message(AddAdState.addr_choice, F.text == SHOW_TEXT)
async def addr_show(message: types.Message, state: FSMContext):
    await message.answer(
        "🏪 Manzilni kiriting\n"
        "(masalan: <i>Toshkent, Chilonzor, 7-kvartal, 15-do'kon</i>):",
        parse_mode="HTML",
        reply_markup=cancel_only_kb(),
    )
    await state.set_state(AddAdState.address)


@router.message(AddAdState.addr_choice, F.text == NOSHOW_TEXT)
async def addr_skip(message: types.Message, state: FSMContext):
    await state.update_data(address=None, lat=None, lon=None)
    await message.answer("Mahsulot rasmini yuboring:", reply_markup=types.ReplyKeyboardRemove())
    await state.set_state(AddAdState.photo)


@router.message(AddAdState.addr_choice)
async def addr_choice_other(message: types.Message):
    await message.answer("Iltimos, tugmalardan birini tanlang.", reply_markup=addr_choice_kb())


@router.message(AddAdState.address, F.text)
async def process_address(message: types.Message, state: FSMContext):
    address = await validate_text(message, 120)
    if address is None:
        return
    if len(address) < 3:
        await message.answer("Manzil juda qisqa. Iltimos, to'liqroq kiriting:")
        return
    await state.update_data(address=address)

    user = get_user(message.from_user.id)
    lat = (user or {}).get("latitude")
    lon = (user or {}).get("longitude")

    if lat is not None and lon is not None:
        await message.answer("📍 Ro'yxatdan o'tganda yuborgan joylashuvingiz:")
        await message.answer_location(lat, lon)
        await message.answer(
            "E'lon shu joylashuv bilan chiqsinmi, yangisini kiritasizmi yoki joylashuvsiz (faqat manzil)?\n\n"
            + LOC_WARNING,
            reply_markup=loc_choice_kb(),
        )
        await state.set_state(AddAdState.loc_choice)
    else:
        await message.answer(
            "📍 Joylashuvingizni yuboring (tugmani bosing) yoki joylashuvsiz davom eting.\n\n" + LOC_WARNING,
            reply_markup=loc_new_kb(),
        )
        await state.set_state(AddAdState.loc_new)


@router.message(AddAdState.loc_choice, F.text == STAY_TEXT)
async def loc_stay(message: types.Message, state: FSMContext):
    user = get_user(message.from_user.id)
    lat = (user or {}).get("latitude")
    lon = (user or {}).get("longitude")
    if lat is None or lon is None:
        await message.answer("📍 Joylashuvingizni yuboring (tugmani bosing):", reply_markup=loc_new_kb())
        await state.set_state(AddAdState.loc_new)
        return
    await state.update_data(lat=lat, lon=lon)
    await message.answer("Mahsulot rasmini yuboring:", reply_markup=types.ReplyKeyboardRemove())
    await state.set_state(AddAdState.photo)


@router.message(AddAdState.loc_choice, F.text == RETRY_TEXT)
async def loc_retry(message: types.Message, state: FSMContext):
    await message.answer(
        "📍 Yangi joylashuvingizni yuboring (tugmani bosing):",
        reply_markup=loc_new_kb(),
    )
    await state.set_state(AddAdState.loc_new)


@router.message(AddAdState.loc_choice, F.text == SKIP_LOC_TEXT)
@router.message(AddAdState.loc_new, F.text == SKIP_LOC_TEXT)
async def loc_skip(message: types.Message, state: FSMContext):
    await state.update_data(lat=None, lon=None)
    await message.answer("Mahsulot rasmini yuboring:", reply_markup=types.ReplyKeyboardRemove())
    await state.set_state(AddAdState.photo)


@router.message(AddAdState.loc_choice)
async def loc_choice_other(message: types.Message):
    await message.answer("Iltimos, tugmalardan birini tanlang.", reply_markup=loc_choice_kb())


@router.message(AddAdState.loc_new, F.location)
async def loc_new_got(message: types.Message, state: FSMContext):
    if getattr(message, "forward_origin", None) or getattr(message, "forward_date", None):
        await message.answer("❌ Yo'naltirilgan lokatsiya qabul qilinmaydi. Tugma orqali yuboring.")
        return
    await state.update_data(lat=message.location.latitude, lon=message.location.longitude)
    await message.answer("Mahsulot rasmini yuboring:", reply_markup=types.ReplyKeyboardRemove())
    await state.set_state(AddAdState.photo)


@router.message(AddAdState.loc_new)
async def loc_new_other(message: types.Message):
    await message.answer(
        "Iltimos, «📍 Joylashuvni yuborish» tugmasini bosing.",
        reply_markup=loc_new_kb(),
    )


@router.message(AddAdState.photo, F.photo)
async def process_photo(message: types.Message, state: FSMContext):
    data = await state.get_data()
    # Tekshiruv uchun o'rtacha o'lchamdagi rasm olinadi (tezroq va arzonroq)
    sized = message.photo[-2] if len(message.photo) > 1 else message.photo[-1]
    await message.bot.send_chat_action(message.chat.id, "typing")
    result = await check_photo(
        message.bot, sized, data.get("category"), data.get("subcategory"), data.get("title")
    )
    verdict, seen = result["verdict"], result["seen"]

    flagged = False
    if verdict == "banned":
        await message.answer(
            "❌ Rasmda taqiqlangan mazmun aniqlandi. Bunday rasm bilan e'lon berib bo'lmaydi.\n"
            "Mahsulotingizning o'z rasmini yuboring."
        )
        await notify_banned_photo(message, message.photo[-1].file_id, seen)
        return
    if verdict == "mismatch":
        await log_event("photo_mismatch", message.from_user.id)
        fails = int(data.get("img_fails") or 0) + 1
        if fails < IMAGE_MAX_ATTEMPTS:
            await state.update_data(img_fails=fails)
            await message.answer(
                f"❌ Bu rasm «{data.get('subcategory')}» bo'limiga mos kelmadi.\n"
                f"Rasmda: {seen or '-'}\n\n"
                "Iltimos, sotayotgan mahsulotingizning o'zini suratga olib yuboring. "
                f"(Urinish {fails}/{IMAGE_MAX_ATTEMPTS})"
            )
            return
        # Oxirgi urinish: rasm qabul qilinadi, lekin adminlar ko'rib chiqadi
        flagged = True
        await message.answer("ℹ️ Rasm admin tomonidan qo'shimcha tekshiriladi.")

    await state.update_data(
        photo_id=message.photo[-1].file_id, photo_flag=flagged, photo_seen=seen, img_fails=0
    )
    user = get_user(message.from_user.id)
    await state.update_data(phone=(user or {}).get("phone") or "")
    data = await state.get_data()

    text = (
        "<b>📋 E'loningiz quyidagicha ko'rinishda:</b>\n\n"
        f"🏷 <b>Kategoriya:</b> {html.escape(data['category'] or '')}\n"
        f"📂 <b>Bo'lim:</b> {html.escape(data.get('subcategory') or '')}\n"
        f"📌 <b>Sarlavha:</b> {html.escape(data['title'] or '')}\n"
        f"📝 <b>Tavsif:</b> {html.escape(data['description'] or '')}\n"
        f"💰 <b>Narx:</b> {html.escape(data['price'] or '')}\n"
    )
    if data.get("address"):
        text += f"🏪 <b>Manzil:</b> {html.escape(data['address'])}\n"
    if data.get("lat") is not None and data.get("lon") is not None:
        text += (
            '🗺 <a href="https://www.google.com/maps?q=%s,%s">Joylashuvni xaritada ko\'rish</a>\n'
            % (data["lat"], data["lon"])
        )
    text += (
        f"📞 <b>Tel:</b> {html.escape(data['phone'])}\n\n"
        "Ma'lumotlar to'g'rimi?"
    )

    builder = InlineKeyboardBuilder()
    builder.button(text="✅ Ha, tasdiqlash", callback_data="confirm_ad")
    builder.button(text="❌ Bekor qilish", callback_data="cancel_ad")
    builder.button(text="🔥 TOP qilish va tasdiqlash", callback_data="confirm_top")
    builder.adjust(2, 1)
    await message.answer_photo(
        photo=data["photo_id"],
        caption=text,
        reply_markup=builder.as_markup(),
        parse_mode="HTML",
    )
    await state.set_state(AddAdState.confirm)


@router.message(AddAdState.photo)
async def process_photo_invalid(message: types.Message):
    await message.answer("Iltimos, rasm formatida yuboring!")


@router.callback_query(F.data == "confirm_ad")
async def confirm_ad(callback: types.CallbackQuery, state: FSMContext):
    await do_confirm(callback, state, with_top=False)


@router.callback_query(F.data == "confirm_top")
async def confirm_top(callback: types.CallbackQuery, state: FSMContext):
    await do_confirm(callback, state, with_top=True)


async def do_confirm(callback: types.CallbackQuery, state: FSMContext, with_top: bool):
    data = await state.get_data()
    user_id = callback.from_user.id

    if not data or "category" not in data:
        await callback.message.answer("❌ Seans eskirgan. Iltimos, qaytadan e'lon bering.")
        await state.clear()
        await callback.answer()
        return

    if user_id != ADMIN_ID:
        count, wait = await asyncio.to_thread(ads_in_last_24h, user_id)
        if count >= DAILY_LIMIT:
            await state.clear()
            await callback.message.answer(limit_text(wait), reply_markup=main_menu(user_id))
            await callback.answer("Limit tugagan", show_alert=True)
            return

    new_ad_id = None
    conn = None
    try:
        conn = get_connection()
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO users (user_id, username, full_name, phone) VALUES (%s, %s, %s, %s) ON CONFLICT (user_id) DO NOTHING;",
            (user_id, callback.from_user.username, callback.from_user.full_name, data.get("phone", "")),
        )
        cur.execute(
            "INSERT INTO ads (user_id, category, subcategory, title, description, price, photo_id, address, latitude, longitude, status) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'active') RETURNING id;",
            (user_id, data["category"], data.get("subcategory"), data["title"], data["description"],
             data["price"], data["photo_id"], data.get("address"), data.get("lat"), data.get("lon")),
        )
        new_ad_id = cur.fetchone()[0]
        conn.commit()
        cur.close()
    except Exception as e:
        logging.exception("E'lonni saqlashda xatolik")
        if conn:
            try:
                conn.rollback()
            except Exception:
                pass
        await callback.answer("❌ Saqlashda xatolik: " + str(e)[:150], show_alert=True)
        return
    finally:
        if conn:
            conn.close()

    try:
        await callback.message.edit_caption(
            caption=f"{callback.message.caption}\n\n✅ E'loningiz muvaffaqiyatli qo'shildi va faollashtirildi!",
            reply_markup=None,
        )
    except Exception:
        pass
    await callback.message.answer("Quyidagi menyudan foydalanishingiz mumkin:", reply_markup=main_menu(user_id))
    if with_top and new_ad_id:
        await callback.message.answer(package_text(data.get("title")), reply_markup=package_kb(new_ad_id))
    if data.get("photo_flag") and new_ad_id:
        await notify_flagged_photo(
            callback.bot, new_ad_id, callback.from_user, data.get("title"),
            data.get("subcategory"), data.get("photo_seen"), data["photo_id"],
        )
    await state.clear()
    await callback.answer("Muvaffaqiyatli saqlandi!")


@router.callback_query(F.data == "cancel_ad")
async def cancel_ad_cb(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    try:
        await callback.message.edit_caption(caption="❌ E'lon berish bekor qilindi.", reply_markup=None)
    except Exception:
        pass
    await callback.message.answer("Asosiy menyu:", reply_markup=main_menu(callback.from_user.id))
    await callback.answer("Bekor qilindi")
