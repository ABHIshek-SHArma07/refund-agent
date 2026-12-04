-- The fake payment provider's own books.
--
-- Deliberately a separate schema: the agent can write to its own tables, but it
-- must not be able to fake what the provider recorded. Rebuilding the agent's
-- schema (db/schema.sql) does not touch this one, just like a real payment
-- service lives outside your database.

CREATE SCHEMA IF NOT EXISTS provider;

CREATE TABLE IF NOT EXISTS provider.refunds (
    key          TEXT PRIMARY KEY,                       -- the idempotency key the agent sent
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    refund_id    TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'succeeded'
                 CHECK (status IN ('succeeded', 'failed')),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
