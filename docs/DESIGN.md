# BiteSpeed Onboarding OS — design, for sign-off before I build

Read the three numbered decisions at the bottom; everything above is what I
propose unless you say otherwise.

---

## 1. What the tracker actually is

83 columns, 60 accounts, Clock in `B2` = **2026-05-31**. The columns divide
cleanly, and the division is the architecture:

**61 entered columns — typed facts somebody observed.**
Identity (`Account ID`, `Brand`, `Segment`, `Plan`, `Plan Value`), dates
(`Trial Start`, `Initial End`, `Effective End`), ownership (`Internal Owner`,
`Sales POC`), a 26-step onboarding checklist (`App Installed` →
`Integrations Live`), and the operational signals (`Escalations`,
`Open Questions`, `Missed Commits`, `Sentiment`, `Blocker Reason/Owner/Age`,
`Next Step Due/Owner`, `Last/Next Cust Update`).

**22 computed columns — pure functions of the 61 and the Clock.**

| Column | Rule, from your own formula |
|---|---|
| `Day Of Trial` | `Clock − Trial Start` |
| `Days Since Update` | `Clock − Last Cust Update` |
| `Expired?` | status In Trial/Extended **and** `Effective End` < Clock |
| `Record Confidence` | Verified / Gap / Stale — five contradiction patterns between claimed setup and observed usage |
| `Stage` | Closed Won → Closed → 1 Kickoff → 2 Integration → 3 Activation → 4 Value Pending → 5 Review Due |
| `Stuck At` | first unmet step across 21 nested conditions |
| `Stuck With` | `VLOOKUP(Stuck At, StepOwners)` |
| `Go-Live Readiness` | Live + Revenue / Live / Setup Only / Not Live |
| `SLA` → `Risk` | Breached / At Risk / On Track → Red / Amber / Green |
| `F1`…`F10` | Expired · Stale · Review Overdue · No Value D7 · Escalation · No Fwd Date · Value Unclaimed · Unowned Blocker · Date Error · 5+ Open Qs |
| `Priority` | first flag that fires, ranked 1–11 |
| `Next Action` | the sentence paired with that flag |

**No LLM touches the second group.** Those 22 become SQL — a view over the
first 61. Deterministic, instant, identical every time, and free. The model's
only job is turning messy input into proposed changes to the 61.

That is the same shape as the last system: the model proposes typed facts,
arithmetic does the rest. `Risk = Red` is computed, never asserted.

---

## 2. Storage — Postgres is truth, the Sheet is a live mirror

```
accounts              immutable identity: Account ID, Brand, Segment, Plan
account_field_updates APPEND-ONLY. one row per field change, ever
v_account_current     fold: latest accepted value of each of the 61 fields
v_account_computed    the 22 derived columns, in SQL, keyed off the Clock
```

Nothing is ever overwritten. "WA Status went Blocked → Live on the 3rd, from
Nidhi's EOD note, quoting this sentence" is a stored row, not a guess. The
Sheet shows current state; the history lives underneath it.

**Sync contract:**
- System → Sheet: immediate on every accepted change.
- Sheet → System: polled every 30–60s plus a Refresh button. A human edit in
  the Sheet is read back and treated as just another input — same reconcile
  path, same evidence trail, author recorded as that editor.
- Conflict (both changed the same cell since last sync): the system never
  silently wins. It writes the human's value and queues the disagreement.

---

## 3. Human input — the piece the last system was missing

```
EOD summary / ad-hoc note                    file (founder only)
  │                                            │
  ├──────────────► normalise ◄─────────────────┤
                       │
                   extract        "WA number is live, Dashboard still not
                       │           active, they asked for 5 more days"
                       ▼
          propose field changes     WA Status → Live
                       │            Dashboard Active → No
                       │            Effective End → +5 days
                       ▼
              ┌── confidence ≥ 0.75 ──► apply, append to log, push to Sheet
              └── below, or conflicts ─► queue, ask the human in the app
                                         └─► their answer applies it
```

The OM picks the client from a dropdown scoped to **their** accounts, types
what happened in plain language, and sees exactly which columns the system
proposes to change before it commits — accept, edit, or reject each one.
That review step is the human-input channel you asked for, and it doubles as
the resolution UI for the queue.

Ambiguity resolves by *asking*, not by guessing: "you said the review moved —
to which date?" with a field to answer.

---

## 4. Roles — taken from the tracker, none invented

| Role | From | Sees | Writes |
|---|---|---|---|
| `founder` | — | all 60 accounts | everything, plus file ingestion, plus creating accounts |
| `onboarding_manager` | `Internal Owner` — Suhasini, Shweta, Rohan, Akanksha, Nidhi | their own accounts only | EOD notes, field changes, comments on their accounts |
| `sales_poc` | `Sales POC` — Anika, Mehul, Vinayak, Tanul, Rohan | accounts where they are POC | `Pricing Stage`, `Sales Last Touch`, comments |

Counts: Suhasini 15, Nidhi 14, Rohan 12, Shweta 10, Akanksha 9 — 60 total.

**Two different Rohans** — one an onboarding manager (12 accounts), one a sales
POC (14 accounts). They get separate user rows and separate logins
(`om.rohan@`, `sales.rohan@`).

This has a consequence worth stating, because it is exactly the kind of thing
that silently corrupts a record: when a note says *"Rohan said the pricing call
moved"*, the name is **ambiguous**. Name resolution therefore refuses to
resolve a bare "Rohan" and asks which one, rather than picking the more
frequent. On any other name it resolves normally. The raw string is always kept
alongside the resolved id, so an unresolved name is visible rather than lost.

Enforced in SQL via `fn_authorized_accounts`, before anything reaches a prompt
or the Sheet API — same gate as before.

**Founder creates accounts:** a form writing `Account ID`, `Brand`, `Segment`,
`Plan`, `Plan Value`, `Trial Start`, dates, and an `Internal Owner` picked from
the five. The row appears in Postgres and in the Sheet in the same transaction.

---

## 5. Comments and the decision log

```
comments(account_id, subject_type, subject_ref, author_id, body, created_at)
         subject_type ∈ { flag, field_change, account }
```

A comment hangs off the specific thing it explains — flag `F5 Escalation` on
`BS-TRIAL-001`, or the update that pushed `Effective End` by 7 days. When the
founder's report lists that flag, the OM's comment is rendered against it:

```
BS-TRIAL-001  Studio Wear 01        Risk: Red     Priority: 1 Expired
  F1 Expired · trial ended 2026-06-14, status still Extended
  F5 Escalation · Esc 4
  └ Nidhi, 3 Jun: "Escalation is the DNS delay, not us — their IT team
    is away until the 9th. Pushed the go/no-go rather than lose them."
```

The founder never has to ask "why is this red" — the explanation travels with
the flag.

---

## 6. Views everyone sees

One tracker view, highlighted by the computed columns — Risk colouring the
row, Priority sorting it, `Next Action` as the right-most column. Scoped by
role, so an OM's version of the same screen shows their 12 rows.

Plus the two the flags make possible: **"needs attention today"** (Priority 1–6,
sorted) and **"nothing outstanding"** (everything on plan) — the second being
the one that tells a founder the system is working.

---

## 7. The Playbook is the other half of the system

`StepOwners` resolved — 20 rows, now hard-coded as a seed table. But the
Playbook carries four more models the tracker references and cannot enforce.
Its own note, row 28:

> *"This workbook DETECTS the violation; it does not prevent the entry. A hard
> gate needs a form or an app and is the next build step."*

That is this build. Four things follow.

### 7.1 Gates — enforced, not merely flagged

Nine gates, each with who holds it and an SLA:

| Gate | Held by | SLA |
|---|---|---|
| App installed | Customer | 24h |
| WA number received | Customer | 48h |
| WA Live | Meta / 360dialog | 48h |
| Email DNS shared | BiteSpeed | 24h |
| Email verified | Customer | 72h |
| Reputation sign-off | BiteSpeed, one person | 48h |
| Platform access | Customer | 48h |
| Pricing | Sales | 72h |
| Chatbot review | Shared | 72h |

The app refuses a downstream milestone whose upstream is blank — at the form,
with the reason shown. Today the sheet records the contradiction and calls the
record `Stale` after the fact; **63 violations are sitting in it right now**
(6 + 10 + 20 + 6 + 1 and the rest). A gate that cannot be violated produces no
stale records at all.

An override stays possible, but it costs a comment explaining why — which is
then attached to the record and visible in the founder's report.

### 7.2 SLA clocks, held-by aware

Each gate ages against its own SLA, and **who holds it is recorded
separately**. Platform latency on `WA Live` is Meta's queue, not the OM's
failure — your playbook says to log them separately, so the breach view splits
by holder. An OM is never shown red for something the customer or Meta owns.

### 7.3 The escalation ladder becomes routing

Seven triggers, each with a destination and a timeframe. Five of them are
already computed columns, so they fire on their own:

| Trigger | Routes to |
|---|---|
| Record marked Stale | account owner, same day |
| 5+ open questions | onboarding manager, same day |
| No value event by day 7 | CS lead, same day |
| Review date passed, no call | sales lead, same day |
| Trial end, no decision | booked go/no-go call, same day |

Each becomes a row in an attention queue with a destination, not a flag
somebody has to notice.

### 7.4 Cadence generates the daily list

`Forward date mandatory` is the sharpest rule you have — no account sits
without a future next-update date, and **43 of 60 fail it today** (that's `F6`).
Combined with proactive-status-every-48h and the day-7 value checkpoint, these
produce each OM's daily list automatically, rather than asking them to work out
what needs chasing.

### 7.5 Why it matters — the capacity model

At 2× volume: 480 touchpoints a month, ~24 accounts per manager, ~156
escalations detected by *the customer*. Your own note is that chasing is manual
and the daily list stops being worked. That's the argument for this system in
one line — **detection currently scales 1:1 with customers noticing, and chase
capacity does not.**

---

## Decisions I need from you

**1 · `StepOwners`** — resolved, read and recorded.

**2 · Logins** — resolved. 11 accounts: `founder@`, five
`om.<name>@` (Suhasini, Shweta, Rohan, Akanksha, Nidhi), five `sales.<name>@`
(Anika, Mehul, Vinayak, Tanul, Rohan). The two Rohans are separate people with
separate rows.

**3 · The Sheet itself.** Do you have a Google Sheet already, or should the
60 rows go up as a new one? And on auth: `gwscli` is OAuth-only — it's built
for interactive terminals, and service-account key files are explicitly not
supported (that's the separate community `gws` tool). For a server that writes
on its own schedule I want a **service account + the Sheets REST API**: no
browser consent, nothing to re-authorise mid-demo. Confirm and I'll write the
setup steps.

---

## Not in scope unless you say

- No synthetic accounts. The 60 real rows seed the database, imported from
  your workbook.
- Clock stays fixed at 2026-05-31, as the sheet has it, so the demo is
  deterministic. Changing one cell re-computes all 22 columns.
- File ingestion (audio/PDF/DOCX) stays, founder-only.
- Branding stripped to neutral tokens; your wrapper drops into one file.

## The sheet sync is incremental

A push compares the tracker against `sheet_sync` — one jsonb row per account
recording exactly what we last wrote there — and sends only the cells that
moved, grouped into contiguous ranges. A pull reads only the entered columns.
`sheet_layout` remembers the row and column order; if either changes, a
cell-level diff would write to the wrong place, so the push rewrites the whole
grid instead. So does a change touching more than 30% of cells, where one
large write is cheaper than describing the differences.

A sheet edit that a gate or a column type refuses becomes a proposal, and the
typed value is recorded as *acknowledged* — not accepted. That stops the same
edit being raised again on every sync, and the push leaves that cell alone
until somebody resolves it, so the person who typed it does not watch it
silently revert.

Measurements, and what breaks first, are in [SCALE.md](SCALE.md).

## Ask, and files

Two things the tracker's 83 columns cannot do: say *why*, and read a file.

**Ask** (`/api/ask`, the Ask tab) answers from both halves at once rather than
routing between them. The structured half is `fn_tracker` — authoritative for
anything factual, and accompanied by counts computed in Python, because a
model asked to total twelve accounts will answer nine, and did. The prose half
is `fn_search_chunks`, which retrieves from notes, comments, forced gates,
accepted changes and uploaded files.

Both halves filter on `fn_authorized_accounts`. An onboarding manager asking
"which accounts are at risk?" is answered about her fourteen because the other
forty-six were never fetched — not because the prompt asked the model to be
discreet. The answer carries its scope back to the UI, so "nothing matched"
and "that is not yours to see" do not look alike.

The corpus is built by `src/index.py`. The chunk kind that earns its keep is
`change`: one sentence per accepted field change — *"BS-TRIAL-008 WA Status
went Not Applicable → Live on 2026-05-31, from Nidhi"* — which retrieves far
better than the raw note it came from, because the answer is already a
sentence rather than a conversation. Every chunk carries a `digest`, so
re-indexing is idempotent and costs nothing.

**Files** (`/api/upload`, founder only) go through `src/ingest.py`: text,
transcripts, `.docx`, PDFs (vision only for pages with no text layer),
spreadsheets, audio (transcribed by Gemini natively) and images. A file is
identified by the sha256 of its bytes, so the same recording uploaded twice
produces nothing the second time. What it says then goes through exactly the
same `propose` path a typed note takes — a file gets no private route into the
log. Which account a file is about is the founder's choice, not the model's.

The original file is not kept. What is kept is its hash, its passages and the
proposals it produced; storing the file itself would mean deciding who may
download it later, which is a different question from who may read what it
says.
