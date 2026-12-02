# The plan, from zero

_What we are building, every concept involved, and the order we build it in._

## 1. The one-sentence goal

> An AI refund agent that can be killed at any moment, resume where it stopped,
> never refund twice, and asks a human before moving real money.

Everything below exists to make that sentence true.

## 2. What a "case" is

- A ticket arrives: `T1001` — "the left side of my headphones stopped working".
- It concerns one order: `O5001` — 8900 cents, purchased 2026-11-14.
- Together they make a **case**: `case_T1001_O5001`.

The case, not the run, is the unit of identity. A retry creates a new **run** of
the same **case**. That distinction is what stops double refunds.

## 3. The seven steps

```
0 read_ticket     ticket text        -> order id, issue
1 lookup_order    order id           -> amount_cents, purchase_date, status
2 check_policy    purchase date      -> within_window?
3 decide_refund   facts + policy     -> refund | deny | escalate   (the only LLM call)
4 create_refund   case + amount      -> provider_refund_id         (money moves HERE)
5 send_email      decision           -> message_id
6 close_case      -                  -> closed
```

Steps 0, 1, 2, 5, 6 are ordinary code. Step 3 is bounded model use. Step 4 is the
dangerous one: it has a side effect outside our database.

## 4. The failure we defend against

Any call to an outside system has an unavoidable gap:

```
1. record "I am about to refund"      <- our database, atomic
2. call the payment provider          <- money moves HERE
3. record "it succeeded"              <- our database, atomic
```

The process can die between 1 and 2, or between 2 and 3. Afterwards the true
state is unknown: the call may never have left, may have succeeded, or may have
timed out. Retrying blindly pays twice. Not retrying leaves the customer unpaid.

Six concepts make this safe. Each one is one table plus one rule.

---

## Concept 1 — Durability: record before you act

**Problem:** memory dies with the process.
**Rule:** every action that matters is written to Postgres *before* it is taken.
**Where:** `runs` + `steps`.
**Why it helps:** after a crash, the database is the only witness.

## Concept 2 — Checkpoints: resume, don't restart

**Problem:** restarting a case from step 0 repeats side effects.
**Mechanism:** after each completed step, write the minimal state needed to
continue.

```sql
INSERT INTO checkpoints (run_id, idx, state) VALUES ($1, $2, $3);
```

`idx` = the step just finished. Resume = newest checkpoint, start at `idx + 1`.
**Where:** `checkpoints`, `UNIQUE (run_id, idx)`.
**Rule:** the step record and the checkpoint are written in **one transaction**,
so "step done" and "state saved" can never disagree.

## Concept 3 — Idempotency: an action happens once

**Problem:** a retry is a new run, so "was this refund already done?" must be
answerable even across runs.
**Mechanism:** a claim row written **before** the provider call, keyed by case:

```
case_T1001_O5001:refund
```

```sql
INSERT INTO idempotency (key, run_id, amount_cents, status)
VALUES ($1, $2, $3, 'claimed')
ON CONFLICT (key) DO NOTHING
RETURNING id;
```

- row returned -> we own the action, call the provider
- no row -> someone already claimed it, do **not** call; read its status

Statuses: `claimed` (call in flight or landed, unknown), `succeeded` (money moved,
id known), `failed` (provider refused), `unknown` (timeout; reconcile).
**Where:** `idempotency`, `UNIQUE (key)` — on the key **alone**, never
`(run_id, key)`, or a retry would compute a fresh key and refund again.

## Concept 4 — Leases and the sweeper: nobody resumes a live worker

**Problem:** a crashed worker leaves a case stuck forever; a living worker must
not be duplicated.
**Mechanism:** while working, a worker owns the run for a time window.

```sql
UPDATE runs
SET lease_owner = $1, lease_expires_at = now() + interval '30 seconds'
WHERE id = $2;
```

- **Lease** = "I own this until this deadline". Expires by itself, so a dead
  process needs no cleanup.
- **Sweeper** = a command that finds expired leases and resumes those runs:

```sql
SELECT id FROM runs
WHERE status = 'running' AND lease_expires_at < now()
ORDER BY updated_at
LIMIT 1
FOR UPDATE SKIP LOCKED;
```

`SKIP LOCKED` means: never wait for a row another worker holds; take a different
one. Two sweepers therefore never resume the same case.

**Where:** `runs.lease_owner`, `runs.lease_expires_at`.
**Two timescales, easy to confuse:** the row **lock** protects the claim
(milliseconds); the **lease** protects the case (minutes, survives crashes).

## Concept 5 — The approval gate: a human for real money

**Rules:** ≤ $50.00 auto-executes; $50.01–$500 waits for a human; > $500 (or
fraud/legal) goes to a human queue and the model may only recommend.

**Mechanism:**

```
step 4 would exceed the threshold
  -> INSERT approvals (run_id, amount_cents, 'pending')
  -> set runs.status = 'pending_approval'
  -> stop. Not an error. Not a retry.
```

Resume path reads the row: `pending` -> park again; `approved` -> proceed;
`rejected` -> close the case, no refund.

**Where:** `approvals`, `UNIQUE (run_id)`.
**Why status alone isn't enough:** the `UPDATE` must include
`AND status = 'pending'`, so a decision can be made once and cannot be flipped.

## Concept 6 — Crash injection and the crash matrix

Windows has no `kill -9`. Instead the runner exits on purpose at a **named
crash point**:

```
CRASH_AT=before_refund   CRASH_AT=during_refund   CRASH_AT=after_refund
CRASH_AT=before_email    CRASH_AT=during_email    CRASH_AT=after_email
```

The acceptance test runs the agent as a **subprocess** with `CRASH_AT` set, then
resumes it, and counts refunds **on the fake provider's side** — not in the
agent's own tables, because the agent must not grade its own homework.

| Crash point | DB knows | Resume does | Outcome |
| --- | --- | --- | --- |
| before refund | nothing | create | 1 refund |
| during refund | key `claimed` | reconcile with provider | 1 refund |
| after refund, before checkpoint | key exists | same key, no-op | 1 refund |
| between refund and email | step done | send once | 1 refund, 1 email |
| during email | email key claimed | skip or confirm | 1 email |
| after email, before close | steps done | close | done |
| never restarted | `running`, lease expired | sweeper resumes | done |

---

## Two rules that keep the project honest

1. **The decision is persisted, never recomputed.** `decide_refund` output is a
   recorded fact. A resume reads it back. Otherwise the action taken would not be
   the action audited — and the model might answer differently the second time.
2. **Side effects are counted where the agent cannot write.** The fake provider
   lives in a separate schema. Tests read it, the agent doesn't.

## The build order

| # | Milestone | New concept | Done when |
| --- | --- | --- | --- |
| M1 | Schema: 6 tables | constraints as logic | `\dt` shows 6, rebuild is repeatable |
| M2 | 7 steps, local run | pure functions | `run T1001 O5001` prints 7 lines |
| M3 | Store: write runs/steps/checkpoints | transactions | one run is visible as rows |
| M4 | Resume from checkpoint | durability | stop at step 5, resume, steps 1–5 are skipped |
| M5 | Idempotency claims | at-most-once effect | retry step 4 -> one refund on the provider |
| M6 | LLM decision + validation | bounded AI | model called once per case; invalid output escalates |
| M7 | Approval gate | human in the loop | $20 auto, $89 waits, $900 queues |
| M8 | Leases + sweeper | unattended recovery | kill mid-run, sweeper finishes it |
| M9 | Crash matrix + chaos | proof | N crashes: 0 duplicate refunds, all recovered |

M1 and M2 are done/in progress. Everything else builds on the store.

## The code map

```
src/refund_agent/
  cli.py         argument parsing only
  runner.py      the loop: claim lease, run steps, checkpoint, release
  steps.py       the seven pure functions (yours)
  store.py       all SQL: claim lease, write step+checkpoint, claim key
  providers/     fake payment, fake email, fake llm (separate schema)
  sweeper.py     find expired leases, resume
tests/
  test_steps.py        pure logic
  test_store.py        transaction + constraint behaviour
  test_crash_matrix.py the acceptance test: kill at every boundary
db/
  schema.sql     structure
  seed.sql       fixtures for tests
```

Rule of thumb: **steps never touch SQL, store never contains business rules.**
That separation is what makes the crash tests cheap.

## The five checks (definition of done)

1. 50 chaos runs, crash at random steps -> 0 duplicate refunds, 0 duplicate emails, 50/50 recovered.
2. Approval survives restart: request, crash, restart, approve, execute exactly once.
3. Thresholds: $20 auto, $89 waits, $900 human queue.
4. `pytest` green with no API key (fixtures / fake model).
5. README states the numbers and how to reproduce them.

## What you write vs what I write

| You | Me |
| --- | --- |
| the seven steps (business rules) | CLI plumbing, file layout |
| the store SQL: claim, checkpoint, resume | test scaffolding, fixtures |
| the runner's transaction boundaries | docs, README, PDFs |
| the crash test assertions | explanations when stuck |

The parts that teach the concepts stay in your hands. The parts that are only
typing don't.

## Vocabulary, one line each

- **run** — one attempt at a case.
- **case** — ticket + order; the identity that survives retries.
- **checkpoint** — saved state after a step.
- **lease** — time-boxed ownership of a run.
- **sweeper** — process that resumes runs with expired leases.
- **idempotency key** — name of a real-world action, so repeating it is a no-op.
- **claim** — the row that says "this action is mine".
- **reconcile** — ask the provider what actually happened when we don't know.
- **fail closed** — when unsure, stop and ask a human (money steps).
- **fail open** — when unsure, keep going (detectors, logging).
