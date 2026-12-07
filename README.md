# BiteSpeed Onboarding OS

A trial-onboarding operating system. Sixty trial accounts move through
onboarding; five onboarding managers, five sales POCs and one founder work
them. A Google Sheet is the surface everyone looks at and types into.
Postgres is what remembers.

**Live:** https://bitespeed-onboarding-os.onrender.com

It exists because a spreadsheet can hold the state but cannot enforce the
operating model. A sheet cannot refuse a value, cannot say who may change
what, cannot tell you why something changed, and cannot answer a question.

---

## The one idea worth understanding first

**Nothing is updated in place.**

An account's identity is immutable. Every fact about it is an appended row
in a log. Current state is a fold over that log, computed when you read it.

```
accounts              identity only, 60 rows, never edited
    |
account_field_log     every fact ever asserted, 3,236 rows, append only
    |
v_account_fields      the fold: latest value per field per account
    |
v_account_flat        61 typed columns
    |
v_account_computed    + 22 derived = the 83-column tracker
```

The consequence is that history is the storage rather than a side effect of
it. "What did this account look like three weeks ago" is a query, not an
archaeology project, and no write can quietly destroy what came before it.

## The second idea: the rules are not in the application

Which accounts you can see, and which fields you may write, are decided in
SQL: `fn_authorized_accounts`, `fn_write_refusal`, `fn_gate_refusal`. The
API's job is to carry a user id to those functions and render what comes
back. A bug in the web layer therefore cannot widen what somebody sees,
because the web layer was never the thing deciding.

Python contains exactly one role check, `founder_only` in `app/main.py`,
and it is a coarse gate on the handful of admin endpoints rather than a
scoping rule. Delete it and the founder-only endpoints become reachable,
but every row they return is still filtered by the SQL above, so nobody
sees an account that was not theirs. That is the test of whether
authorisation is really in the database.

The same applies to the tracker's shape. The 83 columns live in a
`tracker_fields` **table**, as data. Adding a column is an insert, not a
migration.

## What is in here

| Path | What it holds |
|---|---|
| `sql/` | 12 migrations, in order. The system's actual logic lives here |
| `src/` | the engine: log writes, the fold, proposals, Ask, file ingestion, the sheet sync |
| `app/` | FastAPI, and one self-contained HTML page |
| `scripts/` | import, seeding, and the two verification suites |
| `docs/` | the reasoning, in six documents |

## Where to start reading

**[docs/HANDOVER.md](docs/HANDOVER.md)** is the one to open first. It is
written to be read cold, by a person or a model, with no other context: what
it is, where every rule lives, the five ways a fact gets in, the API
surface, what is verified and what is not built.

Then, depending on what you want:

- **[docs/DESIGN.md](docs/DESIGN.md)** for why it is shaped this way, and
  the decisions taken before any of it was built
- **[docs/SCALE.md](docs/SCALE.md)** for what scales and what does not,
  measured against the live database rather than estimated
- **[docs/SETUP.md](docs/SETUP.md)** to run it yourself
- **[docs/DEVIATIONS.md](docs/DEVIATIONS.md)** for where the build departs
  from the design, and why

In the code, `sql/020_computed.sql` and `src/db.py` are where the central
idea becomes concrete.

## What it does

**A tracker that refuses bad input.** Every write goes through one function,
`write_field`, which declines in three ways before it writes: the caller may
not write that field, a gate is unsatisfied, or the value is not one the
column allows.

**An escalation ladder that reaches a person.** Twelve rungs, each resolving
to a real user rather than a desk that nobody staffs. Episodes are rows with
timestamps, which is what makes time-to-acknowledge and time-to-clear
computable at all; a flag on its own is a boolean recomputed on read, so the
moment it first fired is lost unless something writes it down.

**A dashboard of eleven measures**, split into whether the record is true
and whether the system is being used, each carrying the value at risk
alongside the count.

**Ask**, which answers questions over notes, comments and uploaded files,
scoped in SQL like everything else. Every answer carries back which scope
produced it and which passages it drew on, because "nothing matched" and
"that is not yours to see" must never look the same to the person asking.

**A sheet that stays in step.** The sync is incremental and compares
in memory, so a push that changes nothing makes zero API calls.

## How it is verified

Nothing in the docs is estimated. The numbers come from the live database.

- **56 API checks** (`scripts/verify_escalations.py`) run against a running
  server with real tokens, not against the database, because a test that
  called SQL directly would pass even if the API forgot to pass a user id
- **42 render checks** (`scripts/render_check.mjs`) pull the page's script
  out, stub the DOM, and run every screen against payloads captured from the
  live API, asserting no exception and nothing undefined reaching the markup
- **Scale** measured by cloning accounts inside a rolled-back transaction:
  41x the data costs about 6x the time

## Running it

See [docs/SETUP.md](docs/SETUP.md). In short: Python 3.14, a Supabase
project, `pip install -r requirements.txt`, apply `sql/` in order, then
`uvicorn app.main:app`.

`render.yaml` deploys it. Every secret in that file is `sync: false`, so no
value is ever committed. **No key belongs in source or in git**: `.env` is
ignored, and `.env.example` carries the same keys with the values removed.
