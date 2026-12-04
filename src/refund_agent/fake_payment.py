"""A fake payment provider that keeps its own books.

Refunds are stored in the `provider` schema, not in the agent's tables, so a
test can ask the provider "how many refunds did you issue?" without trusting
anything the agent wrote.

Like a real provider, the same key always yields the same refund — never a
second one.
"""

from __future__ import annotations

import hashlib

from .store import connect


def charge(key: str, amount_cents: int) -> dict:
    """Refund `amount_cents` under `key`.

    Returns the refund as the provider sees it. `replayed` is True when this key
    was already charged and the original refund is being returned again.
    """
    refund_id = "pay_" + hashlib.sha1(key.encode()).hexdigest()[:12]

    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO provider.refunds (key, amount_cents, refund_id)
            VALUES (%s, %s, %s)
            ON CONFLICT (key) DO NOTHING
            RETURNING refund_id, amount_cents, status
            """,
            (key, amount_cents, refund_id),
        )
        row = cur.fetchone()
        if row is not None:
            return {
                "refund_id": row[0],
                "amount_cents": row[1],
                "status": row[2],
                "replayed": False,
            }

        cur.execute(
            "SELECT refund_id, amount_cents, status FROM provider.refunds WHERE key = %s",
            (key,),
        )
        row = cur.fetchone()
        assert row is not None
        return {
            "refund_id": row[0],
            "amount_cents": row[1],
            "status": row[2],
            "replayed": True,
        }


def get(key: str) -> dict | None:
    """Did this key ever get charged? None means no."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT refund_id, amount_cents, status FROM provider.refunds WHERE key = %s",
            (key,),
        )
        row = cur.fetchone()
        if row is None:
            return None
        return {"refund_id": row[0], "amount_cents": row[1], "status": row[2]}


def list_refunds(limit: int = 50) -> list[dict]:
    """The newest refunds, as the provider sees them."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT key, amount_cents, refund_id, status, created_at
            FROM provider.refunds
            ORDER BY created_at DESC
            LIMIT %s
            """,
            (limit,),
        )
        return [
            {
                "key": row[0],
                "amount_cents": row[1],
                "refund_id": row[2],
                "status": row[3],
                "created_at": row[4],
            }
            for row in cur.fetchall()
        ]


def count_refunds() -> int:
    """How many refunds exist at the provider, in total."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM provider.refunds")
        return cur.fetchone()[0]
