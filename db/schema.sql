
-- refund_agent schema (dev only: rebuild from scratch)
DROP TABLE IF EXISTS events CASCADE;
DROP TABLE IF EXISTS approvals CASCADE;
DROP TABLE IF EXISTS idempotency CASCADE;
DROP TABLE IF EXISTS checkpoints CASCADE;
DROP TABLE IF EXISTS steps CASCADE;    
DROP TABLE IF EXISTS runs CASCADE;


-- runs: one row per customer case. case_id UNIQUE stops the same case being started twice,
-- and the lease columns let a case abandoned by a crashed worker be picked up again.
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


CREATE TABLE steps (
    id         BIGSERIAL PRIMARY KEY,
    run_id     BIGINT NOT NULL REFERENCES runs(id) ON DELETE RESTRICT,
    -- RESTRICT: a run with recorded steps cannot be deleted; history is audit data.
    idx        INTEGER NOT NULL,
    kind       TEXT NOT NULL,
    input      JSONB,
    output     JSONB,
    status     TEXT NOT NULL CHECK (status IN ('running','done','failed')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
     updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (run_id, idx)
);
CREATE TABLE checkpoints (
    id         BIGSERIAL PRIMARY KEY,
    run_id     BIGINT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    idx        INTEGER NOT NULL,
    state      JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (run_id, idx)
);
CREATE TABLE idempotency (
    id                 BIGSERIAL PRIMARY KEY,
    key                TEXT NOT NULL UNIQUE,
    run_id             BIGINT NOT NULL REFERENCES runs(id) ON DELETE RESTRICT,
    amount_cents       INTEGER NOT NULL CHECK (amount_cents > 0),
    status             TEXT NOT NULL
                       CHECK (status IN ('claimed','succeeded','failed','unknown')),
    provider_refund_id TEXT,
    attempts           INTEGER NOT NULL DEFAULT 1,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE events (
    id         BIGSERIAL PRIMARY KEY,
    run_id     BIGINT REFERENCES runs(id) ON DELETE SET NULL,
    type       TEXT NOT NULL,
    payload    JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE approvals (
    id           BIGSERIAL PRIMARY KEY,
    run_id       BIGINT NOT NULL REFERENCES runs(id) ON DELETE RESTRICT,
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    status       TEXT NOT NULL CHECK (status IN ('pending','approved','rejected')),
    decided_by   TEXT,
    decided_at   TIMESTAMPTZ,
    note         TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (run_id)
);


