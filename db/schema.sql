-- refund_agent schema (dev only: rebuild from scratch)
DROP TABLE IF EXISTS runs CASCADE;
CREATE TABLE runs (
    id               BIGSERIAL PRIMARY KEY,
    case_id          TEXT NOT NULL UNIQUE,
    status           TEXT NOT NULL
                     CHECK (status IN ('running','pending_approval','done','failed','unknown')),
    lease_owner      TEXT,
    lease_expires_at TIMESTAMPTZ,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);