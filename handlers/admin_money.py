import asyncio
import html
import re

from aiogram import Router, types, F
from aiogram.filters import BaseFilter, Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from admins import is_super
from ledger_db import (
    add_entry, balance, get_setting, money_stats, recent_entries, set_setting,
)
from settings import money


class SuperOnly(BaseFilter):
    """Hisob bo'limi faqat bosh admin uchun."""

    async def __call__(self, event) -> bool:
        user = getattr(event, "from_user", None)
        return bool(user) and is_super(user.id)


router = Router()
router.message.filter(SuperOnly())
router.callback_query.filter(SuperOnly())


class MoneyState(StatesGroup):
    amount = State()
    note = State()
    recon = State()


CANCEL_WORDS = {"bekor", "/cancel", "bekor qilish", "❌ bekor qilish"}


def home_kb(auto_on):
    b = InlineKeyboardBuilder()
    b.button(text="➖ Chiqim qo'shish", callback_data="mny:add:out")
    b.button(text="➕ Kirim qo'shish", callback_data="mny:add:in")
    b.button(text="🧾 Oxirgi operatsiyalar", callback_data="mny:list")
    b.button(text="⚖️ Bank bilan solishtirish", callback_data="mny:recon")
    b.button(
        text="🤖 Avto-tasdiq: " + ("YOQIQ ✅" if auto_on else "O'CHIQ ⛔"),
        callback_data="mny:auto",
    )
    b.button(text="🏠 Panel", callback_data="adm:home")
    b.adjust(2, 1, 1, 1, 1)
    return b.as_markup()


async def home_text():
    total, today_in, month_in, month_out = await asyncio.to_thread(money_stats)
    auto_on = (await asyncio.to_thread(get_setting, "auto_approve", "0")) == "1"
    text = (
        "<b>💰 Hisob</b>\n\n"
        f"Botdagi hisob: <b>{money(total)} so'm</b>\n\n"
        f"📈 Bugun kirim: {money(today_in)} so'm\n"
        f"📈 Shu oy kirim: {money(month_in)} so'm\n"
        f"📉 Shu oy chiqim: {money(month_out)} so'm\n\n"
        "Hisob faqat tasdiqlangan TOP cheklaridan va sizning qo'lda kiritgan "
        "kirim-chiqimlaringizdan iborat. Bot bank kartasini ko'rmaydi."
    )
    return text, auto_on


async def show_home(target, edit=False):
    text, auto_on = await home_text()
    kb = home_kb(auto_on)
    if edit:
        try:
            await target.edit_text(text, parse_mode="HTML", reply_markup=kb)
            return
        except Exception:
            pass
    await target.answer(text, parse_mode="HTML", reply_markup=kb)


@router.message(Command("hisob"))
async def hisob_cmd(message: types.Message, state: FSMContext):
    await state.clear()
    await show_home(message)


@router.callback_query(F.data == "mny:home")
async def hisob_home(cb: types.CallbackQuery, state: FSMContext):
    await cb.answer()
    await state.clear()
    await show_home(cb.message, edit=True)


@router.callback_query(F.data == "mny:list")
async def hisob_list(cb: types.CallbackQuery):
    await cb.answer()
    rows = await asyncio.to_thread(recent_entries, 10)
    if not rows:
        text = "Hali operatsiya yo'q."
    else:
        lines = ["<b>🧾 Oxirgi operatsiyalar</b>\n"]
        for kind, amount, note, created in rows:
            sign = "➕" if kind == "in" else "➖"
            lines.append(f"{sign} {money(amount)} so'm • {html.escape(note or '-')} • {created:%d.%m %H:%M}")
        text = "\n".join(lines)
    b = InlineKeyboardBuilder()
    b.button(text="⬅️ Hisob", callback_data="mny:home")
    await cb.message.answer(text, parse_mode="HTML", reply_markup=b.as_markup())


@router.callback_query(F.data == "mny:auto")
async def hisob_auto(cb: types.CallbackQuery):
    now_on = (await asyncio.to_thread(get_setting, "auto_approve", "0")) == "1"
    await asyncio.to_thread(set_setting, "auto_approve", "0" if now_on else "1")
    await cb.answer("O'chirildi" if now_on else "Yoqildi", show_alert=True)
    await show_home(cb.message, edit=True)


@router.callback_query(F.data.startswith("mny:add:"))
async def hisob_add(cb: types.CallbackQuery, state: FSMContext):
    kind = cb.data.split(":")[2]
    await state.set_state(MoneyState.amount)
    await state.update_data(kind=kind)
    await cb.answer()
    word = "CHIQIM (kartadan olingan pul)" if kind == "out" else "KIRIM (qo'shimcha tushum)"
    await cb.message.answer(f"{word}. Summani so'mda yozing (masalan: 50000).\nBekor qilish: <code>bekor</code>", parse_mode="HTML")


def parse_amount(text):
    digits = re.sub(r"\D", "", text or "")
    return int(digits) if digits else None


@router.message(MoneyState.amount, F.text)
async def got_amount(message: types.Message, state: FSMContext):
    if message.text.strip().lower() in CANCEL_WORDS:
        await state.clear()
        await message.answer("Bekor qilindi.")
        return
    amount = parse_amount(message.text)
    if not amount or amount <= 0 or amount > 10_000_000_000:
        await message.answer("Iltimos, summani raqam bilan yozing (masalan: 50000).")
        return
    await state.update_data(amount=amount)
    await state.set_state(MoneyState.note)
    await message.answer("Izoh yozing (masalan: «kartadan yechildi», «naqd»). Izoh kerak bo'lmasa, nuqta yozing.")


@router.message(MoneyState.note, F.text)
async def got_note(message: types.Message, state: FSMContext):
    if message.text.strip().lower() in CANCEL_WORDS:
        await state.clear()
        await message.answer("Bekor qilindi.")
        return
    data = await state.get_data()
    note = message.text.strip()
    if note == ".":
        note = "qo'lda kiritildi"
    await asyncio.to_thread(add_entry, data["kind"], data["amount"], note, message.from_user.id)
    await state.clear()
    await message.answer("✅ Yozildi.")
    await show_home(message)


@router.callback_query(F.data == "mny:recon")
async def hisob_recon(cb: types.CallbackQuery, state: FSMContext):
    await state.set_state(MoneyState.recon)
    await cb.answer()
    await cb.message.answer(
        "Bank ilovasidagi hozirgi qoldiqni so'mda yozing. Botdagi hisob bilan solishtiraman.\n"
        "Bekor qilish: <code>bekor</code>",
        parse_mode="HTML",
    )


@router.message(MoneyState.recon, F.text)
async def got_recon(message: types.Message, state: FSMContext):
    if message.text.strip().lower() in CANCEL_WORDS:
        await state.clear()
        await message.answer("Bekor qilindi.")
        return
    bank = parse_amount(message.text)
    if bank is None:
        await message.answer("Iltimos, qoldiqni raqam bilan yozing.")
        return
    bot_total = await asyncio.to_thread(balance)
    await state.clear()
    diff = bank - bot_total
    if diff == 0:
        text = f"✅ Mos keladi: bank va botdagi hisob bir xil ({money(bank)} so'm)."
    elif diff > 0:
        text = (
            f"Bank: {money(bank)} so'm\nBot: {money(bot_total)} so'm\n\n"
            f"ℹ️ Bankda {money(diff)} so'm ko'proq. Hisobga yozilmagan kirim bo'lishi mumkin "
            "(masalan, to'g'ridan-to'g'ri o'tkazma). Kerak bo'lsa «➕ Kirim qo'shish» orqali yozing."
        )
    else:
        text = (
            f"Bank: {money(bank)} so'm\nBot: {money(bot_total)} so'm\n\n"
            f"⚠️ Botda {money(-diff)} so'm ko'proq. Bu soxta chek bo'lishi mumkin, yoki kartadan olingan "
            "pul hisobga chiqim bo'lib yozilmagan. Avval «🧾 Oxirgi operatsiyalar» ni tekshiring."
        )
    await message.answer(text)
