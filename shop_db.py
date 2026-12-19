from database import get_connection


def init_shops():
    """Do'konlar jadvalini yaratadi (bor bo'lsa tegmaydi)."""
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS shops (
                id SERIAL PRIMARY KEY,
                owner_id BIGINT UNIQUE NOT NULL,
                name TEXT NOT NULL,
                description TEXT,
                address TEXT,
                verified BOOLEAN DEFAULT FALSE,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
        """)
        cur.execute("ALTER TABLE shops ADD COLUMN IF NOT EXISTS photo_id TEXT;")
        conn.commit()
    finally:
        cur.close()
        conn.close()


_KEYS = ["id", "owner_id", "name", "description", "address", "verified", "photo_id"]
_SELECT = ("SELECT s.id, s.owner_id, s.name, s.description, s.address, s.verified, s.photo_id "
           "FROM shops s")


def save_shop(owner_id, name, description, address, photo_id=None):
    """Do'kon ochadi. Egasining do'koni bor bo'lsa, ma'lumotlarini yangilaydi."""
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """INSERT INTO shops (owner_id, name, description, address, photo_id)
               VALUES (%s, %s, %s, %s, %s)
               ON CONFLICT (owner_id) DO UPDATE SET
                 name = EXCLUDED.name,
                 description = EXCLUDED.description,
                 address = EXCLUDED.address,
                 photo_id = EXCLUDED.photo_id
               RETURNING id;""",
            (owner_id, name, description, address, photo_id),
        )
        shop_id = cur.fetchone()[0]
        conn.commit()
        return shop_id
    finally:
        cur.close()
        conn.close()


def get_shop_by_owner(owner_id):
    conn = get_connection()
    conn.set_autocommit(True)
    cur = conn.cursor()
    try:
        cur.execute(_SELECT + " WHERE s.owner_id = %s;", (owner_id,))
        row = cur.fetchone()
        return dict(zip(_KEYS, row)) if row else None
    finally:
        cur.close()
        conn.close()


def get_shop_by_id(shop_id):
    """Mijozlarga ko'rsatish uchun: egasi bloklangan bo'lsa, do'kon ko'rinmaydi."""
    conn = get_connection()
    conn.set_autocommit(True)
    cur = conn.cursor()
    try:
        cur.execute(
            _SELECT + " LEFT JOIN users u ON u.user_id = s.owner_id "
            "WHERE s.id = %s "
            "AND NOT (COALESCE(u.is_banned, FALSE) AND (u.ban_until IS NULL OR u.ban_until > NOW()));",
            (shop_id,),
        )
        row = cur.fetchone()
        return dict(zip(_KEYS, row)) if row else None
    finally:
        cur.close()
        conn.close()


def get_shops_by_owners(owner_ids):
    """E'lonlar ro'yxati uchun: {egasi_id: {id, name, verified}} (bitta so'rov bilan)."""
    ids = list({int(i) for i in owner_ids})
    if not ids:
        return {}
    conn = get_connection()
    conn.set_autocommit(True)
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT owner_id, id, name, verified FROM shops WHERE owner_id = ANY(%s);",
            (ids,),
        )
        return {r[0]: {"id": r[1], "name": r[2], "verified": r[3]} for r in cur.fetchall()}
    finally:
        cur.close()
        conn.close()


def delete_shop(owner_id):
    """Egasining do'konini o'chiradi. E'lonlariga tegmaydi. O'chgan bo'lsa True."""
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute("DELETE FROM shops WHERE owner_id = %s;", (owner_id,))
        n = cur.rowcount
        conn.commit()
        return n > 0
    finally:
        cur.close()
        conn.close()
