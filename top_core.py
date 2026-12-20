from database import get_connection


def approve_request(req_id, by_user):
    """TOP so'rovini tasdiqlaydi: muddat qo'shiladi va pul hisobga KIRIM bo'lib yoziladi.
    by_user = 0 bo'lsa, AI avtomatik tasdiqlagan.
    Natija: {"status": "ok" | "no_ad" | "done", ...}
      done  = so'rov allaqachon ko'rib chiqilgan (ikkinchi marta bosilgan)
      no_ad = pul hisobga yozildi, lekin e'lon o'chirilgan ekan
    """
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "UPDATE top_requests SET status = 'approved', decided_by = %s, decided_at = NOW() "
            "WHERE id = %s AND status IN ('pending', 'ai_rejected') RETURNING ad_id, user_id, days, price;",
            (by_user, req_id),
        )
        row = cur.fetchone()
        if not row:
            conn.rollback()
            return {"status": "done"}
        ad_id, user_id, days, price = row
        cur.execute(
            "INSERT INTO ledger (kind, amount, note, ref_request_id, by_user) "
            "VALUES ('in', %s, %s, %s, %s) ON CONFLICT DO NOTHING;",
            (price, f"TOP #{req_id}", req_id, by_user),
        )
        cur.execute(
            "UPDATE ads SET top_until = GREATEST(COALESCE(top_until, NOW()::timestamp), NOW()::timestamp) "
            "+ make_interval(days => %s) WHERE id = %s RETURNING top_until;",
            (days, ad_id),
        )
        ad = cur.fetchone()
        conn.commit()
        return {
            "status": "ok" if ad else "no_ad",
            "user_id": user_id,
            "ad_id": ad_id,
            "price": price,
            "until": ad[0] if ad else None,
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()
