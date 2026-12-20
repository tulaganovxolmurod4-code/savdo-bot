import asyncio
import base64
import hashlib
import html
import io
import json
import logging
import re
from datetime import datetime, timedelta, timezone

import aiohttp

from image_check import GROQ_API_KEY, GROQ_VISION_MODEL, URL, enabled
from settings import TOP_CARD_NUMBER, money

# ---- Qoidalar (kerak bo'lsa shu raqamlarni o'zgartirasiz) ----
TZ = timezone(timedelta(hours=5))   # O'zbekiston vaqti
MAX_AGE_MIN = 15        # chek vaqti paket tanlanganidan necha daqiqa oldin bo'lishi mumkin
FUTURE_MIN = 10         # chek vaqti hozirdan necha daqiqa keyin bo'lishi mumkin (soat farqi)
TAMPER_REVIEW = 60      # shu balldan yuqori: adminga "shubhali" deb boradi
TAMPER_SOFT = 35        # shu balldan yuqori: avtomatik tasdiqlanmaydi
AUTO_MAX_AMOUNT = 50000 # avtomatik tasdiq faqat shu summagacha
AUTO_MIN_HISTORY = 2    # avtomatik tasdiq uchun oldin necha marta tasdiqlangan TOP bo'lishi kerak

EXTRACT_PROMPT = """You read payment receipts (screenshots) from Uzbek payment apps and banks (Click, Payme, Uzum, Humo, Uzcard, Paynet, bank apps).
Answer with ONLY a JSON object:
{"is_receipt": true or false, "app": "...", "status": "success" or "failed" or "pending" or "unknown", "amount": integer in so'm or null, "datetime": "YYYY-MM-DD HH:MM" or null, "receiver_card_last4": "1234" or null, "receiver_name": "..." or null, "receipt_no": "..." or null}
Rules:
- Read only what is visible. If something is not visible, use null. Never guess or invent digits.
- amount: the transferred amount as an integer in so'm (remove spaces and separators). Do not add fees.
- datetime: exactly as shown on the receipt, 24-hour format, do not convert time zones.
- receiver_card_last4: last 4 digits of the RECEIVER card if visible (cards are often masked like 5614 **** **** 6830). Not the sender card.
- receipt_no: the transaction or check number (not the card number).
- status: "success" only if the receipt clearly says it is paid or successful (for example "Muvaffaqiyatli", "Успешно", "To'langan").
- If the image is not a payment receipt, set is_receipt to false."""

FORENSIC_PROMPT = """You are a fraud analyst. Check whether this payment-receipt screenshot has been digitally edited (amount, name, date, card or status changed).
Look at: different fonts or sizes between digits and lines; blur or sharpness that differs around the amount, date or card; unevenly spaced or misaligned digits; text off the baseline; color or background patches behind text; copied or cut-out areas; interface elements that look wrong for a real payment app; compression artifacts concentrated around some text.
Answer with ONLY a JSON object:
{"tamper_score": integer from 0 to 100, "signals": ["short phrase in Uzbek (Latin script)", ...at most 4], "looks_like_real_app": true or false}
0 means no sign of editing, 100 means obviously edited. Do not invent signals: if you see none, return a low score and an empty list."""


def expected_last4():
    digits = re.sub(r"\D", "", TOP_CARD_NUMBER or "")
    return digits[-4:] if len(digits) >= 4 else None


def _parse(text):
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:
        return None


async def _ask(image_b64, prompt):
    payload = {
        "model": GROQ_VISION_MODEL,
        "temperature": 0,
        "max_tokens": 1500,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"}},
            ],
        }],
    }
    try:
        timeout = aiohttp.ClientTimeout(total=45)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                URL, json=payload, headers={"Authorization": f"Bearer {GROQ_API_KEY}"}
            ) as resp:
                if resp.status != 200:
                    logging.warning("Chek AI javobi: %s %s", resp.status, (await resp.text())[:300])
                    return None
                data = await resp.json()
        content = data["choices"][0]["message"]["content"]
        parsed = _parse(content)
        if parsed is None:
            logging.warning("Chek AI javobini o'qib bo'lmadi: %s", (content or "")[:300])
        return parsed
    except Exception as e:
        logging.warning("Chek AI xatosi: %s", e)
        return None


def _to_int(v):
    if v is None:
        return None
    s = re.sub(r"[.,]\d{1,2}$", "", str(v).strip())
    digits = re.sub(r"\D", "", s)
    return int(digits) if digits else None


def _clean_str(v, limit=60):
    v = re.sub(r"\s+", " ", str(v or "")).strip()
    return v[:limit] or None


def normalize_extract(raw):
    raw = raw if isinstance(raw, dict) else {}
    last4 = re.sub(r"\D", "", str(raw.get("receiver_card_last4") or ""))
    no = re.sub(r"\W", "", str(raw.get("receipt_no") or "")).upper()
    status = str(raw.get("status") or "unknown").lower()
    return {
        "is_receipt": raw.get("is_receipt") is True,
        "app": _clean_str(raw.get("app"), 30),
        "status": status if status in ("success", "failed", "pending") else "unknown",
        "amount": _to_int(raw.get("amount")),
        "datetime": _clean_str(raw.get("datetime"), 20),
        "last4": last4[-4:] if len(last4) >= 4 else None,
        "receiver_name": _clean_str(raw.get("receiver_name")),
        "receipt_no": no if len(no) >= 5 else None,
    }


def normalize_forensic(raw):
    if not isinstance(raw, dict):
        return {"tamper": None, "signals": [], "real_app": None}
    try:
        tamper = max(0, min(100, int(raw.get("tamper_score"))))
    except (TypeError, ValueError):
        tamper = None
    signals = [_clean_str(s, 80) for s in (raw.get("signals") or []) if s][:4]
    real = raw.get("looks_like_real_app")
    return {"tamper": tamper, "signals": [s for s in signals if s], "real_app": real if isinstance(real, bool) else None}


async def check_receipt(bot, file_id, expected_amount, shown_at):
    """Chekni o'qiydi va tahrir izlarini qidiradi. {"status": "ok" | "disabled" | "error", ...}"""
    if not enabled():
        return {"status": "disabled"}
    buf = io.BytesIO()
    await bot.download(file_id, destination=buf)
    raw = buf.getvalue()
    img_hash = hashlib.sha256(raw).hexdigest()
    b64 = base64.b64encode(raw).decode()
    ex_raw, fx_raw = await asyncio.gather(_ask(b64, EXTRACT_PROMPT), _ask(b64, FORENSIC_PROMPT))
    if ex_raw is None:
        return {"status": "error"}
    return {
        "status": "ok",
        "ex": normalize_extract(ex_raw),
        "fx": normalize_forensic(fx_raw),
        "hash": img_hash,
    }


def parse_dt(s):
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime((s or "").strip(), fmt).replace(tzinfo=TZ)
        except ValueError:
            continue
    return None


def decide(result, expected_amount, shown_at_ts, dup, history, auto_on, now=None):
    """Qaror: reject (aniq yaroqsiz), review (admin ko'radi) yoki auto (avtomatik tasdiq).
    Qaytaradi: {"verdict", "reasons": [...], "clean": bool, "user_text": str}"""
    ex, fx = result["ex"], result["fx"]
    now = now or datetime.now(TZ)
    hard, soft = [], []

    if not ex["is_receipt"]:
        hard.append("Rasm to'lov cheki emas")
    if ex["status"] == "failed":
        hard.append("To'lov muvaffaqiyatsiz ko'rinadi")
    elif ex["status"] in ("pending", "unknown") and ex["is_receipt"]:
        soft.append("To'lov holati aniq emas (muvaffaqiyatli deb yozilmagan)")

    if dup:
        if dup["status"] == "approved":
            hard.append(f"Bu chek oldin ishlatilgan (so'rov #{dup['id']})")
        else:
            soft.append(f"Shu chek boshqa so'rovda ham bor (#{dup['id']})")

    if ex["is_receipt"]:
        if ex["amount"] is None:
            soft.append("Summa o'qilmadi")
        elif ex["amount"] != expected_amount:
            soft.append(f"Summa mos emas: chekda {money(ex['amount'])}, kerak {money(expected_amount)}")

        want = expected_last4()
        if ex["last4"] is None:
            soft.append("Qabul qiluvchi karta oxiri ko'rinmadi")
        elif want and ex["last4"] != want:
            soft.append(f"Boshqa kartaga o'tkazilgan (****{ex['last4']})")

        dt = parse_dt(ex["datetime"])
        if dt is None:
            soft.append("Chek vaqti o'qilmadi")
        else:
            if shown_at_ts:
                shown = datetime.fromtimestamp(shown_at_ts, TZ)
                if dt < shown - timedelta(minutes=MAX_AGE_MIN):
                    soft.append(f"Chek eski: {dt:%d.%m %H:%M} (karta ko'rsatilgandan oldin)")
            if dt > now + timedelta(minutes=FUTURE_MIN):
                soft.append(f"Chek vaqti kelajakda: {dt:%d.%m %H:%M}")

        if fx["tamper"] is None:
            soft.append("Tahrir tekshiruvi ishlamadi")
        elif fx["tamper"] >= TAMPER_REVIEW:
            soft.append(f"Tahrir belgilari bor ({fx['tamper']}/100)")
        elif fx["tamper"] >= TAMPER_SOFT:
            soft.append(f"Tahrir xavfi o'rtacha ({fx['tamper']}/100)")
        if fx["real_app"] is False:
            soft.append("Haqiqiy to'lov ilovasiga o'xshamaydi")
        for s in fx["signals"][:3]:
            soft.append(f"Belgi: {s}")

    if hard:
        return {"verdict": "reject", "reasons": hard + soft, "clean": False, "user_text": hard[0]}

    clean = not soft and (fx["tamper"] is not None and fx["tamper"] < TAMPER_SOFT)
    can_auto = (
        clean and auto_on and history >= AUTO_MIN_HISTORY
        and ex["amount"] is not None and ex["amount"] <= AUTO_MAX_AMOUNT
    )
    if can_auto:
        return {"verdict": "auto", "reasons": [], "clean": True, "user_text": ""}
    reasons = list(soft)
    if clean and not reasons:
        if not auto_on:
            note = "avtomatik tasdiq o'chiq"
        elif history < AUTO_MIN_HISTORY:
            note = f"yangi foydalanuvchi (oldin {history} ta tasdiqlangan TOP)"
        else:
            note = "summa avtomatik tasdiq limitidan katta"
        reasons = [f"Hammasi mos, lekin {note}"]
    return {"verdict": "review", "reasons": reasons, "clean": clean, "user_text": ""}


def report_text(result, decision):
    """Adminga ko'rsatiladigan qisqa AI hisoboti (HTML)."""
    ex, fx = result["ex"], result["fx"]
    v = decision["verdict"]
    if v == "auto":
        badge = "✅ Hammasi mos, avtomatik tasdiqlandi"
    elif v == "reject":
        badge = "❌ AI rad etdi"
    elif decision["clean"]:
        badge = "✅ Hammasi mos"
    else:
        badge = "⚠️ Shubhali, o'zingiz tekshiring"
    read = []
    if ex["amount"] is not None:
        read.append(f"{money(ex['amount'])} so'm")
    if ex["datetime"]:
        read.append(html.escape(ex["datetime"]))
    if ex["last4"]:
        read.append(f"karta ****{ex['last4']}")
    if ex["receipt_no"]:
        read.append(f"№{html.escape(ex['receipt_no'][:20])}")
    lines = ["🤖 <b>AI tekshiruvi:</b> " + badge]
    if read:
        lines.append("O'qildi: " + " • ".join(read))
    if fx["tamper"] is not None:
        lines.append(f"Tahrir xavfi: {fx['tamper']}/100")
    for r in decision["reasons"][:5]:
        lines.append("• " + html.escape(r[:90]))
    return "\n".join(lines)
