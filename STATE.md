# Project State

_Update this before ending a session. It is the cold-start memory._

- **Milestone:** Stage A — schema
- **Done:** brief v2 (PDF deltas), reference model test, project scaffold, dependencies installed, PostgreSQL database `refund_agent` created, pytest green (14 passed), first commit `de15ada` on `main`, GitHub CLI authenticated as `ABHIshek-SHArma07`
- **Next:** write `db/schema.sql` (6 tables: runs, steps, checkpoints, idempotency, approvals, events)
- **Blocked:** none
- **Frozen decisions:** phase 2 (self-healing) deferred; money in integer cents; idempotency keys are case-based; $50.00 auto boundary; PostgreSQL 17 native; no Docker/Redis/ORM
- **Open questions:** none
