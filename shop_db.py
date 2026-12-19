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
        conn.commit()
    finally:
        cur.close()
        conn.close()


_KEYS = ["id", "owner_id", "name", "description", "address", "verified"]
_SELECT = "SELECT s.id, s.owner_id, s.name, s.description, s.address, s.verified FROM shops s"


def save_shop(owner_id, name, description, address):
    """Do'kon ochadi. Egasining do'koni bor bo'lsa, ma'lumotlarini yangilaydi."""
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """INSERT INTO shops (owner_id, name, description, address)
               VALUES (%s, %s, %s, %s)
               ON CONFLICT (owner_id) DO UPDATE SET
                 name = EXCLUDED.name,
                 description = EXCLUDED.description,
                 address = EXCLUDED.address
               RETURNING id;""",
            (owner_id, name, description, address),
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
