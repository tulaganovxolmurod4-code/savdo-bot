import asyncio
import html
import logging
import re
from datetime import datetime, timedelta

from aiogram import Router, types, F
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.utils.keyboard import InlineKeyboardBuilder

import maintenance
import tools_db as tdb
from categories import CATEGORIES
from handlers.admin_money import SuperOnly, CANCEL_WORDS
from ledger_db import get_setting, set_setting
from settings import money

router = Router()
router.message.filter(SuperOnly())
router.callback_query.filter(SuperOnly())


class ToolState(StatesGroup):
    bc_msg = State()
    w_add = State()
    w_del = State()


_bc = {"running": False, "stop": False, "task": None}


def menu_kb(maint_on):
    b = InlineKeyboardBuilder()
    b.button(text="📈 O'sish", callback_data="tl:growth")
    b.button(text="📂 Bo'limlar", callback_data="tl:cats")
    b.button(text="🤖 AI statistikasi", callback_data="tl:ai")
    b.button(text="📣 Hammaga xabar", callback_data="tl:bc")
    b.button(text="🔤 So'zlar", callback_data="tl:words")
    b.button(text="💾 Zaxira nusxa", callback_data="tl:backup")
    b.button(
        text="🛠 Texnik rejim: " + ("YOQIQ ⛔" if maint_on else "o'chiq ✅"),
        callback_data="tl:maint",
    )
    b.button(text="🏠 Panel", callback_data="adm:home")
    b.adjust(2, 2, 2, 1, 1)
    return b.as_markup()


def back_kb(extra=None):
    b = InlineKeyboardBuilder()
    for text, data in (extra or []):
        b.button(text=text, callback_data=data)
    b.button(text="⬅️ Vositalar", callback_data="tl:home")
    b.adjust(1)
    return b.as_markup()


async def show_menu(target, edit=False):
    on = (await asyncio.to_thread(get_setting, "maintenance", "0")) == "1"
    text = "<b>🧰 Vositalar</b>\n\nKerakli bo'limni tanlang."
    if on:
        text += "\n\n⛔ <b>Texnik rejim YOQIQ:</b> oddiy foydalanuvchilar botdan foydalana olmaydi, faqat adminlar ishlaydi."
    kb = menu_kb(on)
    if edit:
        try:
            await target.edit_text(text, parse_mode="HTML", reply_markup=kb)
            return
        except Exception:
            pass
    await target.answer(text, parse_mode="HTML", reply_markup=kb)


@router.callback_query(F.data == "tl:home")
async def tools_home(cb: types.CallbackQuery, state: FSMContext):
    await cb.answer()
    await state.clear()
    await show_menu(cb.message, edit=True)


# ---------------- 📈 O'sish ----------------

@router.callback_query(F.data == "tl:growth")
async def tools_growth(cb: types.CallbackQuery):
    await cb.answer()
    users, ads, days = await asyncio.to_thread(tdb.growth_stats)
    lines = [
        "<b>📈 O'sish</b>\n",
        f"👥 Yangi odamlar: bugun <b>{users[0]}</b> • 7 kun <b>{users[1]}</b> • 30 kun <b>{users[2]}</b> (jami {users[3]})",
        f"📋 Yangi e'lonlar: bugun <b>{ads[0]}</b> • 7 kun <b>{ads[1]}</b> • 30 kun <b>{ads[2]}</b> (jami {ads[3]})",
        "\n<b>Oxirgi 7 kun:</b>",
    ]
    for d, u, a in days:
        lines.append(f"{d:%d.%m} — 👥 +{u}   📋 +{a}")
    await cb.message.answer("\n".join(lines), parse_mode="HTML", reply_markup=back_kb())


# ---------------- 📂 Bo'limlar ----------------

@router.callback_query(F.data == "tl:cats")
async def tools_cats(cb: types.CallbackQuery):
    await cb.answer()
    rows = await asyncio.to_thread(tdb.category_stats)
    lines = ["<b>📂 Bo'limlar bo'yicha e'lonlar</b> (faol / jami)\n"]
    seen = set()
    for cat, active, total in rows:
        seen.add(cat)
        lines.append(f"{html.escape(cat)} — <b>{active}</b> / {total}")
    empty = [c for c in CATEGORIES if c not in seen]
    if empty:
        lines.append("\n⚪ <b>E'lon yo'q bo'limlar:</b>\n" + ", ".join(html.escape(c) for c in empty))
    if not rows:
        lines = ["Hali e'lonlar yo'q."]
    await cb.message.answer("\n".join(lines), parse_mode="HTML", reply_markup=back_kb())


# ---------------- 🤖 AI statistikasi ----------------

@router.callback_query(F.data == "tl:ai")
async def tools_ai(cb: types.CallbackQuery):
    await cb.answer()
    events, checks, total_ads = await asyncio.to_thread(tdb.ai_stats)

    def ev(kind):
        return events.get(kind, (0, 0))

    gen, conf = ev("ai_ad_generated"), ev("ai_ad_confirmed")
    ban, mis = ev("photo_banned"), ev("photo_mismatch")
    auto_on = (await asyncio.to_thread(get_setting, "auto_approve", "0")) == "1"
    lines = [
        "<b>🤖 AI statistikasi</b> (7 kun / jami)\n",
        "<b>AI bilan e'lon berish</b>",
        f"• AI matn yozdi: {gen[0]} / {gen[1]}",
        f"• Foydalanuvchi tasdiqladi: {conf[0]} / {conf[1]}",
        f"• Barcha e'lonlar (hamma usul): {total_ads}",
        "\n<b>Rasm tekshiruvi</b>",
        f"• Taqiqlangan rasm to'sildi: {ban[0]} / {ban[1]}",
        f"• Mos kelmagan rasm rad etildi: {mis[0]} / {mis[1]}",
        "\n<b>TOP cheklari (AI)</b>",
        f"• Hammasi mos, admin ko'rdi: {checks.get('review', 0)}",
        f"• AI rad etdi: {checks.get('reject', 0)}",
        f"• AI avtomatik tasdiqladi: {checks.get('auto', 0)}",
        f"• Avto-tasdiq hozir: {'YOQIQ ✅' if auto_on else 'O`CHIQ ⛔'}".replace("`", "'"),
        "\nℹ️ Hodisalar hisobi shu yangilanishdan boshlab yuritiladi, oldingilari yo'q.",
    ]
    await cb.message.answer("\n".join(lines), parse_mode="HTML", reply_markup=back_kb())


# ---------------- 🛠 Texnik rejim ----------------

@router.callback_query(F.data == "tl:maint")
async def tools_maint(cb: types.CallbackQuery):
    now_on = (await asyncio.to_thread(get_setting, "maintenance", "0")) == "1"
    await asyncio.to_thread(set_setting, "maintenance", "0" if now_on else "1")
    maintenance.invalidate()
    if now_on:
        await cb.answer("✅ Texnik rejim o'chirildi. Bot hammaga ochiq.", show_alert=True)
    else:
        await cb.answer(
            "⛔ Texnik rejim yoqildi. Faqat adminlar ishlaydi. Ishingiz tugagach, o'chirishni unutmang.",
            show_alert=True,
        )
    await show_menu(cb.message, edit=True)


# ---------------- 💾 Zaxira nusxa ----------------

@router.callback_query(F.data == "tl:backup")
async def tools_backup(cb: types.CallbackQuery):
    await cb.answer("Tayyorlanmoqda...")
    try:
        data, counts = await asyncio.to_thread(tdb.dump_all_tables)
    except Exception:
        logging.exception("Zaxira nusxa tayyorlashda xatolik")
        await cb.message.answer("❌ Zaxira nusxani tayyorlab bo'lmadi. Keyinroq urinib ko'ring.")
        return
    stamp = (datetime.utcnow() + timedelta(hours=5)).strftime("%Y-%m-%d_%H-%M")
    rows = "\n".join(f"• {t}: {n}" for t, n in counts.items())
    await cb.message.answer_document(
        types.BufferedInputFile(data, filename=f"zaxira_{stamp}.zip"),
        caption=(
            "💾 Zaxira nusxa tayyor.\n\n"
            f"{rows}\n\n"
            "⚠️ Faylda foydalanuvchilar telefon raqamlari bor. Uni xavfsiz joyda saqlang va hech kimga bermang."
        )[:1000],
    )


# ---------------- 🔤 So'zlar ----------------

def words_kb():
    b = InlineKeyboardBuilder()
    b.button(text="➕ So'z qo'shish", callback_data="tl:w_add")
    b.button(text="➖ So'z o'chirish", callback_data="tl:w_del")
    b.button(text="⬅️ Vositalar", callback_data="tl:home")
    b.adjust(2, 1)
    return b.as_markup()


@router.callback_query(F.data == "tl:words")
async def tools_words(cb: types.CallbackQuery, state: FSMContext):
    await cb.answer()
    await state.clear()
    words = await asyncio.to_thread(tdb.list_words)
    shown = ", ".join(html.escape(w) for w in words[:80]) or "hali yo'q"
    more = f"\n…va yana {len(words) - 80} ta" if len(words) > 80 else ""
    await cb.message.answer(
        "<b>🔤 Qo'shimcha taqiqlangan so'zlar</b>\n\n"
        f"Soni: <b>{len(words)}</b>\n{shown}{more}\n\n"
        "Bular botdagi tayyor taqiq ro'yxatiga (qurol, giyohvand, so'kinish va h.k.) qo'shimcha ishlaydi.",
        parse_mode="HTML",
        reply_markup=words_kb(),
    )


@router.callback_query(F.data == "tl:w_add")
async def words_add_start(cb: types.CallbackQuery, state: FSMContext):
    await cb.answer()
    await state.set_state(ToolState.w_add)
    await cb.message.answer(
        "Taqiqlanadigan so'z yoki iboralarni yozing. Bir nechta bo'lsa, vergul bilan ajrating.\n"
        "Masalan: <code>kredit beraman, tezkor pul</code>\n\nBekor qilish: <code>bekor</code>",
        parse_mode="HTML",
    )


def _norm_word(w):
    w = w.lower().strip()
    for ch in ("‘", "’", "ʻ", "ʼ", "`", "´"):
        w = w.replace(ch, "'")
    return re.sub(r"\s+", " ", w)


@router.message(ToolState.w_add, F.text)
async def words_add_done(message: types.Message, state: FSMContext):
    if message.text.strip().lower() in CANCEL_WORDS:
        await state.clear()
        await message.answer("Bekor qilindi.")
        return
    raw = re.split(r"[,\n]", message.text)
    words = []
    for w in raw:
        w = _norm_word(w)
        if 2 <= len(w) <= 40 and w not in words:
            words.append(w)
    words = words[:20]
    if not words:
        await message.answer("Hech narsa topilmadi. So'zni 2-40 belgi qilib yozing.")
        return
    await asyncio.to_thread(tdb.add_words, words, message.from_user.id)
    await state.clear()
    await message.answer(
        "✅ Qo'shildi: " + ", ".join(html.escape(w) for w in words) + "\nBot shu zahoti ishlata boshlaydi.",
        parse_mode="HTML",
        reply_markup=back_kb([("🔤 So'zlar ro'yxati", "tl:words")]),
    )


@router.callback_query(F.data == "tl:w_del")
async def words_del_start(cb: types.CallbackQuery, state: FSMContext):
    await cb.answer()
    await state.set_state(ToolState.w_del)
    await cb.message.answer("O'chiriladigan so'zni aynan yozilgani bilan yozing.\nBekor qilish: <code>bekor</code>", parse_mode="HTML")


@router.message(ToolState.w_del, F.text)
async def words_del_done(message: types.Message, state: FSMContext):
    if message.text.strip().lower() in CANCEL_WORDS:
        await state.clear()
        await message.answer("Bekor qilindi.")
        return
    ok = await asyncio.to_thread(tdb.remove_word, _norm_word(message.text))
    await state.clear()
    await message.answer(
        "✅ O'chirildi." if ok else "Bunday so'z ro'yxatda yo'q.",
        reply_markup=back_kb([("🔤 So'zlar ro'yxati", "tl:words")]),
    )


# ---------------- 📣 Hammaga xabar ----------------

@router.callback_query(F.data == "tl:bc")
async def bc_start(cb: types.CallbackQuery, state: FSMContext):
    await cb.answer()
    if _bc["running"]:
        await cb.message.answer("⏳ Hozir boshqa xabar yuborilmoqda. Tugashini kuting.")
        return
    await state.set_state(ToolState.bc_msg)
    await cb.message.answer(
        "📣 Yubormoqchi bo'lgan xabarni shu yerga yuboring: matn, rasm yoki rasm bilan matn.\n"
        "Qanday yuborsangiz, shunday ko'rinishda hammaga boradi.\n\nBekor qilish: <code>bekor</code>",
        parse_mode="HTML",
    )


@router.message(ToolState.bc_msg)
async def bc_got(message: types.Message, state: FSMContext):
    if message.text and message.text.strip().lower() in CANCEL_WORDS:
        await state.clear()
        await message.answer("Bekor qilindi.")
        return
    n_all, n_sell = await asyncio.to_thread(tdb.audience_counts)
    await state.update_data(src_chat=message.chat.id, src_msg=message.message_id)
    b = InlineKeyboardBuilder()
    b.button(text=f"✅ Hammaga ({n_all})", callback_data="tl:bc_all")
    b.button(text=f"✅ Faqat e'lon berganlarga ({n_sell})", callback_data="tl:bc_sell")
    b.button(text="❌ Bekor qilish", callback_data="tl:bc_cancel")
    b.adjust(1)
    await message.reply("👆 Shu xabar yuboriladi. Kimlarga yuboramiz?", reply_markup=b.as_markup())


@router.callback_query(F.data == "tl:bc_cancel")
async def bc_cancel(cb: types.CallbackQuery, state: FSMContext):
    await state.clear()
    await cb.answer("Bekor qilindi")
    try:
        await cb.message.edit_text("Bekor qilindi.")
    except Exception:
        pass


async def run_broadcast(bot, status_msg, src_chat, src_msg, ids):
    sent = blocked = failed = 0
    total = len(ids)
    stopped = False
    stop_kb = InlineKeyboardBuilder()
    stop_kb.button(text="⛔ To'xtatish", callback_data="tl:bc_stop")
    try:
        for i, uid in enumerate(ids, 1):
            if _bc["stop"]:
                stopped = True
                break
            try:
                await bot.copy_message(uid, src_chat, src_msg)
                sent += 1
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after + 1)
                try:
                    await bot.copy_message(uid, src_chat, src_msg)
                    sent += 1
                except Exception:
                    failed += 1
            except TelegramForbiddenError:
                blocked += 1
            except Exception:
                failed += 1
            if i % 40 == 0:
                try:
                    await status_msg.edit_text(
                        f"📣 Yuborilmoqda... {i}/{total}", reply_markup=stop_kb.as_markup()
                    )
                except Exception:
                    pass
            await asyncio.sleep(0.05)
    finally:
        _bc["running"] = False
        _bc["stop"] = False
    head = "⛔ To'xtatildi" if stopped else "✅ Yuborish tugadi"
    try:
        await status_msg.edit_text(
            f"{head}\n\n📨 Yetkazildi: {sent}\n🚫 Botni bloklagan: {blocked}\n⚠️ Xatolik: {failed}\nJami: {total}"
        )
    except Exception:
        pass


async def _start_bc(cb: types.CallbackQuery, state: FSMContext, only_sellers):
    data = await state.get_data()
    if "src_msg" not in data:
        await cb.answer("Seans eskirgan. Qaytadan boshlang.", show_alert=True)
        return
    if _bc["running"]:
        await cb.answer("Boshqa xabar yuborilmoqda.", show_alert=True)
        return
    ids = await asyncio.to_thread(tdb.broadcast_ids, only_sellers)
    await state.clear()
    if not ids:
        await cb.answer("Yuboriladigan odam yo'q.", show_alert=True)
        return
    await cb.answer()
    _bc["running"], _bc["stop"] = True, False
    stop_kb = InlineKeyboardBuilder()
    stop_kb.button(text="⛔ To'xtatish", callback_data="tl:bc_stop")
    status = await cb.message.answer(f"📣 Yuborilmoqda... 0/{len(ids)}", reply_markup=stop_kb.as_markup())
    _bc["task"] = asyncio.create_task(
        run_broadcast(cb.bot, status, data["src_chat"], data["src_msg"], ids)
    )


@router.callback_query(F.data == "tl:bc_all")
async def bc_all(cb: types.CallbackQuery, state: FSMContext):
    await _start_bc(cb, state, False)


@router.callback_query(F.data == "tl:bc_sell")
async def bc_sell(cb: types.CallbackQuery, state: FSMContext):
    await _start_bc(cb, state, True)


@router.callback_query(F.data == "tl:bc_stop")
async def bc_stop(cb: types.CallbackQuery):
    _bc["stop"] = True
    await cb.answer("To'xtatilmoqda...")
