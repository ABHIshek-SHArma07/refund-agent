# Project State

_Update this before ending a session. It is the cold-start memory._

- **Milestone:** Stage A — schema
- **Done:** brief v2 (PDF deltas), reference model test, project scaffold, dependencies installed, PostgreSQL database `refund_agent` created, pytest green (14 passed), first commit `de15ada` on `main`, GitHub CLI authenticated as `ABHIshek-SHArma07`, SQLTools connected to `refund_agent` as connection `local`, `runs` table written by user in `db/schema.sql` and applied to the DB (verified via `information_schema`). `runs` = id BIGSERIAL PK, case_id TEXT NOT NULL UNIQUE, status TEXT NOT NULL CHECK(...), lease_owner TEXT, lease_expires_at TIMESTAMPTZ, created_at/updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
- **Next:** user writes `steps` table in `db/schema.sql` (FK `run_id -> runs(id)` with explicit ON DELETE, `idx` INTEGER NOT NULL, `kind` TEXT NOT NULL, `input`/`output` JSONB, `status` TEXT, `created_at`), plus `UNIQUE (run_id, idx)`; drop order `steps` before `runs`
- **Blocked:** none
- **Tooling notes (learned the hard way):**
  - Run `db/schema.sql` with `psql -U postgres -d refund_agent -v ON_ERROR_STOP=1 -f db/schema.sql` from the project root. SQLTools opens one result tab per statement, which is unusable for scripts — keep SQLTools for ad-hoc `SELECT`s and browsing only.
  - `psql -f` paths are relative to the current folder. Terminal must be in the project root, not `db\`.
  - "Code language not supported" was **Code Runner** (`formulahendry.code-runner`), not SQLTools. Use the `▷ Run on active connection` code lens, right-click → Run Selected Query, or `SQLTools: Run Selected Text`.
  - Foreign keys must be created after their parent table in the same file (order matters in `schema.sql`).
- **Frozen decisions:** phase 2 (self-healing) deferred; money in integer cents; idempotency keys are case-based; $50.00 auto boundary; PostgreSQL 17 native; no Docker/Redis/ORM
- **Open questions:** none
