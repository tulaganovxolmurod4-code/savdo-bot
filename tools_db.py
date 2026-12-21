import asyncio
import csv
import io
import logging
import zipfile
from datetime import datetime, timedelta

import filters
from database import get_connection

TASHKENT = timedelta(hours=5)  # baza UTC da, O'zbekiston UTC+5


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


def init_tools():
    """Hodisalar jadvali va qo'shimcha taqiqlangan so'zlar jadvalini yaratadi."""
    for sql in [
        """CREATE TABLE IF NOT EXISTS events (
               id SERIAL PRIMARY KEY,
               kind TEXT NOT NULL,
               user_id BIGINT,
               created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
           );""",
        "CREATE INDEX IF NOT EXISTS idx_events_kind_time ON events (kind, created_at);",
        """CREATE TABLE IF NOT EXISTS custom_words (
               word TEXT PRIMARY KEY,
               added_by BIGINT,
               created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
           );""",
    ]:
        try:
            _run(sql)
        except Exception:
            logging.exception("init_tools: jadval yaratib bo'lmadi")
    reload_words()


# ---------------- Hodisalar (AI statistikasi uchun) ----------------

def _log(kind, user_id):
    _run("INSERT INTO events (kind, user_id) VALUES (%s, %s);", (kind, user_id))


async def log_event(kind, user_id):
    """Hodisani yozadi. Xato bo'lsa ham bot ishini to'xtatmaydi."""
    try:
        await asyncio.to_thread(_log, kind, user_id)
    except Exception as e:
        logging.warning("Hodisani yozib bo'lmadi (%s): %s", kind, e)


# ---------------- Taqiqlangan so'zlar ----------------

def reload_words():
    rows = _run("SELECT word FROM custom_words ORDER BY word;", mode="all")
    filters.set_custom_words([r[0] for r in rows])


def list_words():
    return [r[0] for r in _run("SELECT word FROM custom_words ORDER BY word;", mode="all")]


def add_words(words, by_user):
    for w in words:
        _run(
            "INSERT INTO custom_words (word, added_by) VALUES (%s, %s) ON CONFLICT DO NOTHING;",
            (w, by_user),
        )
    reload_words()


def remove_word(word):
    row = _run("DELETE FROM custom_words WHERE word = %s RETURNING word;", (word,), "one")
    reload_words()
    return bool(row)


# ---------------- Statistika ----------------

def _bounds():
    tk = datetime.utcnow() + TASHKENT
    day = tk.replace(hour=0, minute=0, second=0, microsecond=0)
    return tk, day


def growth_stats():
    tk, day = _bounds()
    d_today = day - TASHKENT
    d_7 = day - timedelta(days=6) - TASHKENT
    d_30 = day - timedelta(days=29) - TASHKENT

    def counts(table, extra=""):
        r = _run(
            f"""SELECT COUNT(*) FILTER (WHERE created_at >= %s),
                       COUNT(*) FILTER (WHERE created_at >= %s),
                       COUNT(*) FILTER (WHERE created_at >= %s),
                       COUNT(*)
                FROM {table} {extra};""",
            (d_today, d_7, d_30),
            "one",
        )
        return tuple(int(x) for x in r)

    users = counts("users", "WHERE COALESCE(is_registered, FALSE)")
    ads = counts("ads")

    def per_day(table, extra=""):
        rows = _run(
            f"""SELECT (created_at + interval '5 hours')::date, COUNT(*) FROM {table}
                WHERE created_at >= %s {extra} GROUP BY 1;""",
            (d_7,),
            "all",
        )
        return {d: int(c) for d, c in rows}

    u_day = per_day("users", "AND COALESCE(is_registered, FALSE)")
    a_day = per_day("ads")
    days = []
    for i in range(6, -1, -1):
        d = (day - timedelta(days=i)).date()
        days.append((d, u_day.get(d, 0), a_day.get(d, 0)))
    return users, ads, days


def category_stats():
    rows = _run(
        "SELECT category, COUNT(*) FILTER (WHERE status = 'active'), COUNT(*) FROM ads "
        "GROUP BY category ORDER BY 2 DESC, 3 DESC;",
        mode="all",
    )
    return [(c or "-", int(a), int(t)) for c, a, t in rows]


def ai_stats():
    tk, day = _bounds()
    d_7 = day - timedelta(days=6) - TASHKENT
    rows = _run(
        "SELECT kind, COUNT(*) FILTER (WHERE created_at >= %s), COUNT(*) FROM events GROUP BY kind;",
        (d_7,),
        "all",
    )
    events = {k: (int(w), int(t)) for k, w, t in rows}
    checks = _run(
        "SELECT COALESCE(ai_verdict, 'none'), COUNT(*) FROM top_requests GROUP BY 1;",
        mode="all",
    )
    total_ads = int(_run("SELECT COUNT(*) FROM ads;", mode="one")[0])
    return events, {k: int(c) for k, c in checks}, total_ads


# ---------------- Xabar yuborish ----------------

_ACTIVE = (
    "COALESCE(u.is_registered, FALSE) "
    "AND NOT (COALESCE(u.is_banned, FALSE) AND (u.ban_until IS NULL OR u.ban_until > NOW()))"
)


def audience_counts():
    row = _run(
        f"""SELECT COUNT(*),
                   COUNT(*) FILTER (WHERE EXISTS (SELECT 1 FROM ads a WHERE a.user_id = u.user_id))
            FROM users u WHERE {_ACTIVE};""",
        mode="one",
    )
    return int(row[0]), int(row[1])


def broadcast_ids(only_sellers):
    extra = " AND EXISTS (SELECT 1 FROM ads a WHERE a.user_id = u.user_id)" if only_sellers else ""
    rows = _run(f"SELECT u.user_id FROM users u WHERE {_ACTIVE}{extra} ORDER BY u.user_id;", mode="all")
    return [r[0] for r in rows]


# ---------------- Zaxira nusxa ----------------

def dump_all_tables():
    """Barcha jadvallarni CSV qilib zip ichiga soladi. (zip baytlari, {jadval: qatorlar soni})"""
    conn = get_connection()
    cur = conn.cursor()
    counts = {}
    buf = io.BytesIO()
    try:
        cur.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_type = 'BASE TABLE' ORDER BY 1;"
        )
        tables = [r[0] for r in cur.fetchall()]
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for t in tables:
                cur.execute('SELECT * FROM "%s";' % t.replace('"', '""'))
                cols = [d[0] for d in cur.description]
                rows = cur.fetchall()
                sio = io.StringIO()
                w = csv.writer(sio)
                w.writerow(cols)
                w.writerows(rows)
                z.writestr(f"{t}.csv", sio.getvalue())
                counts[t] = len(rows)
        conn.rollback()
    finally:
        cur.close()
        conn.close()
    return buf.getvalue(), counts
