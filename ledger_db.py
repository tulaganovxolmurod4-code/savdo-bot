import logging
from datetime import datetime, timedelta

from database import get_connection

TASHKENT = timedelta(hours=5)  # baza UTC da ishlaydi, O'zbekiston UTC+5


def init_ledger():
    """Hisob (kirim-chiqim), sozlamalar va chek tekshiruvi ustunlarini yaratadi."""
    conn = get_connection()
    cur = conn.cursor()
    try:
        for sql in [
            """CREATE TABLE IF NOT EXISTS ledger (
                   id SERIAL PRIMARY KEY,
                   kind TEXT NOT NULL,
                   amount BIGINT NOT NULL,
                   note TEXT,
                   ref_request_id INT,
                   by_user BIGINT,
                   created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
               );""",
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_ledger_ref ON ledger (ref_request_id) "
            "WHERE ref_request_id IS NOT NULL AND kind = 'in';",
            "CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT);",
            "ALTER TABLE top_requests ADD COLUMN IF NOT EXISTS ai_verdict TEXT;",
            "ALTER TABLE top_requests ADD COLUMN IF NOT EXISTS ai_note TEXT;",
            "ALTER TABLE top_requests ADD COLUMN IF NOT EXISTS ai_tamper INT;",
            "ALTER TABLE top_requests ADD COLUMN IF NOT EXISTS ai_receipt_no TEXT;",
            "ALTER TABLE top_requests ADD COLUMN IF NOT EXISTS ai_hash TEXT;",
            "ALTER TABLE top_requests ADD COLUMN IF NOT EXISTS ai_amount BIGINT;",
            "ALTER TABLE top_requests ADD COLUMN IF NOT EXISTS ai_dt TEXT;",
            "CREATE INDEX IF NOT EXISTS idx_top_ai_receipt_no ON top_requests (ai_receipt_no);",
            "CREATE INDEX IF NOT EXISTS idx_top_ai_hash ON top_requests (ai_hash);",
        ]:
            try:
                cur.execute(sql)
                conn.commit()
            except Exception:
                conn.rollback()
                logging.exception("init_ledger: so'rov bajarilmadi: %s", sql[:80])
    finally:
        cur.close()
        conn.close()


def _run(sql, params=(), mode="none"):
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute(sql, params)
        res = None
        if mode == "one":
            res = cur.fetchone()
        elif mode == "all":
            res = cur.fetchall()
        conn.commit()
        return res
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


# ---------------- Sozlamalar ----------------

def get_setting(key, default=""):
    row = _run("SELECT value FROM app_settings WHERE key = %s;", (key,), "one")
    return row[0] if row and row[0] is not None else default


def set_setting(key, value):
    _run(
        "INSERT INTO app_settings (key, value) VALUES (%s, %s) "
        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value;",
        (key, str(value)),
    )


# ---------------- Hisob ----------------

def add_entry(kind, amount, note, by_user):
    """kind: 'in' (kirim) yoki 'out' (chiqim)."""
    _run(
        "INSERT INTO ledger (kind, amount, note, by_user) VALUES (%s, %s, %s, %s);",
        (kind, int(amount), (note or "")[:200], by_user),
    )


def balance():
    row = _run(
        "SELECT COALESCE(SUM(CASE WHEN kind = 'in' THEN amount ELSE -amount END), 0) FROM ledger;",
        mode="one",
    )
    return int(row[0])


def money_stats():
    """(umumiy hisob, bugungi kirim, shu oy kirim, shu oy chiqim) — Toshkent vaqti bo'yicha."""
    tk = datetime.utcnow() + TASHKENT
    day_start = tk.replace(hour=0, minute=0, second=0, microsecond=0) - TASHKENT
    month_start = tk.replace(day=1, hour=0, minute=0, second=0, microsecond=0) - TASHKENT
    row = _run(
        """SELECT
             COALESCE(SUM(CASE WHEN kind = 'in' THEN amount ELSE -amount END), 0),
             COALESCE(SUM(amount) FILTER (WHERE kind = 'in' AND created_at >= %s), 0),
             COALESCE(SUM(amount) FILTER (WHERE kind = 'in' AND created_at >= %s), 0),
             COALESCE(SUM(amount) FILTER (WHERE kind = 'out' AND created_at >= %s), 0)
           FROM ledger;""",
        (day_start, month_start, month_start),
        "one",
    )
    return tuple(int(x) for x in row)


def recent_entries(limit=10):
    rows = _run(
        "SELECT kind, amount, note, created_at FROM ledger ORDER BY id DESC LIMIT %s;",
        (limit,),
        "all",
    )
    return [(k, int(a), n, c + TASHKENT) for k, a, n, c in rows]


# ---------------- Chek tekshiruvi uchun yordamchilar ----------------

def count_requests_24h(user_id):
    row = _run(
        "SELECT COUNT(*) FROM top_requests WHERE user_id = %s AND created_at > NOW()::timestamp - interval '24 hours';",
        (user_id,),
        "one",
    )
    return int(row[0])


def approved_count(user_id):
    row = _run(
        "SELECT COUNT(*) FROM top_requests WHERE user_id = %s AND status = 'approved';",
        (user_id,),
        "one",
    )
    return int(row[0])


def find_duplicate(req_id, receipt_no, img_hash, amount, dt):
    """Shu chek oldin ishlatilganmi? {'id', 'status'} yoki None. Tasdiqlangani birinchi turadi."""
    conds, params = [], []
    if receipt_no:
        conds.append("ai_receipt_no = %s")
        params.append(receipt_no)
    if img_hash:
        conds.append("ai_hash = %s")
        params.append(img_hash)
    if amount and dt:
        conds.append("(ai_amount = %s AND ai_dt = %s)")
        params += [amount, dt]
    if not conds:
        return None
    row = _run(
        "SELECT id, status FROM top_requests WHERE id <> %s AND status IN ('approved', 'pending') "
        f"AND ({' OR '.join(conds)}) ORDER BY (status = 'approved') DESC, id LIMIT 1;",
        tuple([req_id] + params),
        "one",
    )
    return {"id": row[0], "status": row[1]} if row else None


def save_ai_result(req_id, verdict, note, tamper, receipt_no, img_hash, amount, dt):
    _run(
        "UPDATE top_requests SET ai_verdict = %s, ai_note = %s, ai_tamper = %s, ai_receipt_no = %s, "
        "ai_hash = %s, ai_amount = %s, ai_dt = %s WHERE id = %s;",
        (verdict, (note or "")[:500], tamper, receipt_no, img_hash, amount, dt, req_id),
    )


def mark_ai_rejected(req_id):
    """Faqat hali ko'rilmagan (pending) so'rovni AI rad etgan deb belgilaydi."""
    return _run(
        "UPDATE top_requests SET status = 'ai_rejected', decided_at = NOW() "
        "WHERE id = %s AND status = 'pending' RETURNING id;",
        (req_id,),
        "one",
    )
