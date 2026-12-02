"""Every SQL statement in the project lives here.

Rules:

- steps.py never imports this module; it stays pure.
- runner.py never writes SQL; it calls these functions.
- each function opens its own connection, so a transaction is one function call.
"""

from __future__ import annotations

import json
import os

import psycopg
from dotenv import load_dotenv

load_dotenv()


def connect() -> psycopg.Connection:
    """Open a connection using DATABASE_URL from .env."""
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL is not set; copy .env.example to .env")
    return psycopg.connect(url)


def create_run(case_id: str) -> tuple[int, bool]:
    """Start a run for this case, or find the existing one.

    Returns (run_id, created). `created` is False when the case already had a run,
    which is normal: the same case may be retried, but it must never start twice.

    ON CONFLICT DO NOTHING is why this is safe: the UNIQUE constraint on
    runs.case_id decides, not a SELECT-then-INSERT in Python.
    """
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO runs (case_id, status)
            VALUES (%s, 'running')
            ON CONFLICT (case_id) DO NOTHING
            RETURNING id
            """,
            (case_id,),
        )
        row = cur.fetchone()
        if row is not None:
            return row[0], True

        # Case already exists: reuse its run.
        cur.execute("SELECT id FROM runs WHERE case_id = %s", (case_id,))
        existing = cur.fetchone()
        if existing is None:
            raise RuntimeError(f"could not create or find run for {case_id}")
        return existing[0], False


def record_step(
    run_id: int,
    idx: int,
    kind: str,
    input_data: dict,
    output_data: dict,
    state: dict,
) -> None:
    """Write the finished step and the checkpoint at that point, atomically.

    One connection, one transaction, two inserts. If the process dies between
    them, the transaction rolls back and neither row exists: the case resumes
    from the previous checkpoint instead of claiming a step it cannot restore.
    """
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO steps (run_id, idx, kind, input, output, status)
            VALUES (%s, %s, %s, %s::jsonb, %s::jsonb, 'done')
            """,
            (run_id, idx, kind, json.dumps(input_data), json.dumps(output_data)),
        )
        cur.execute(
            """
            INSERT INTO checkpoints (run_id, idx, state)
            VALUES (%s, %s, %s::jsonb)
            """,
            (run_id, idx, json.dumps(state)),
        )


def latest_checkpoint(run_id: int) -> tuple[int, dict] | None:
    """Return (idx, state) of the newest checkpoint, or None for a fresh run."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT idx, state FROM checkpoints WHERE run_id = %s ORDER BY idx DESC LIMIT 1",
            (run_id,),
        )
        row = cur.fetchone()
        return (row[0], row[1]) if row else None


def finish_run(run_id: int) -> None:
    """Mark the run done, and drop the lease: nobody owns it any more."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            UPDATE runs
            SET status = 'done', lease_owner = NULL, lease_expires_at = NULL, updated_at = now()
            WHERE id = %s
            """,
            (run_id,),
        )


def claim_key(key: str, run_id: int, amount_cents: int) -> bool:
    """Try to own a real-world action before performing it.

    True  -> the key is ours; the caller may perform the side effect.
    False -> someone already claimed it; the caller must NOT perform it again.

    The UNIQUE constraint does the deciding. Two workers calling this at the same
    instant cannot both get True, which an `if not exists: ...` in Python cannot
    promise.
    """
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO idempotency (key, run_id, amount_cents, status)
            VALUES (%s, %s, %s, 'claimed')
            ON CONFLICT (key) DO NOTHING
            RETURNING id
            """,
            (key, run_id, amount_cents),
        )
        return cur.fetchone() is not None


def get_claim(key: str) -> dict | None:
    """Read what is already known about this action, if anything."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT key, status, provider_refund_id, amount_cents
            FROM idempotency
            WHERE key = %s
            """,
            (key,),
        )
        row = cur.fetchone()
        if row is None:
            return None
        return {
            "key": row[0],
            "status": row[1],
            "provider_refund_id": row[2],
            "amount_cents": row[3],
        }


def complete_claim(key: str, provider_refund_id: str) -> None:
    """Record the provider's answer on an existing claim."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            UPDATE idempotency
            SET status = 'succeeded', provider_refund_id = %s, updated_at = now()
            WHERE key = %s
            """,
            (provider_refund_id, key),
        )