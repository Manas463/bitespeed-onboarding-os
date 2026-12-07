# BiteSpeed Onboarding OS — handover brief

Written to be read cold, by a person or by a model picking this up with no
other context. Everything here is as built on 2026-12-07 and verified against
the live database, not planned.

---

## 1. What it is

A trial-onboarding operating system for BiteSpeed. 60 trial accounts move
through onboarding; five onboarding managers, five sales POCs and one founder
work them. A Google Sheet is the surface everyone looks at and types into.
Postgres is what remembers.

It exists because a spreadsheet can hold the state but cannot enforce the
operating model: it cannot refuse a value, cannot say who may change what,
cannot tell you why something changed, and cannot answer a question.

The architecture is borrowed from an earlier system (Consuma Intelligence) —
append-only log, folded views, LLM proposals a human accepts — and refitted
to a tracker instead of a meeting corpus.

## 2. The central idea

**Nothing is updated in place.** An account's identity is immutable; every
fact about it is a row in an append-only log; current state is a fold over
that log, computed on read.

```
accounts            identity only: id, the two owner ids, who created it
account_field_log   append-only. one row per field change, ever. 3,236 rows
   ↓ fold (latest seq per field)
v_account_fields    jsonb: field_key -> current value
   ↓ typed
v_account_flat      61 named, typed columns
   ↓ pure SQL, no LLM
v_account_computed  + 22 derived columns = the 83-column tracker
```

Consequences worth understanding before changing anything:

- Current state **cannot drift** from history, because it has no independent
  existence. There is no `update` on a fact anywhere in the codebase.
- "WA Status went Blocked → Live on the 3rd, from Nidhi's note, quoting this
  sentence" is a **stored fact**, not a reconstruction.
- The 22 computed columns are never written, never guessed, never produced by
  a model. They are SQL translations of the workbook's own formulas.

## 3. The column registry

The tracker's 83 columns live in the `tracker_fields` **table**, as data —
not as a table definition. Adding a column to the tracker is an `insert`
plus regenerating two files, not a schema migration.

| | count |
|---|---|
| entered (stored in the log) | **61** |
| computed (pure SQL) | **22** |

Entered columns by type: 21 `yesno`, 13 `enum`, 10 `date`, 10 `numeric`,
5 `text`, 2 `numeric_na`.

`numeric_na` exists because the source workbook puts the literal string
`"Not Applicable"` in numeric columns. In Excel text compares greater than
any number, so `"Not Applicable" > 0` is TRUE and the workbook silently
marks those accounts live. The SQL does not reproduce that bug — the one
deliberate difference, documented in [DEVIATIONS.md](DEVIATIONS.md) #1.

`sql/003_fields.sql` and `sql/010_flat_view.sql` are **generated** by
`scripts/gen_fields.py` from the source workbook. Do not hand-edit them.

## 4. Where the rules live

All scoping and all gating is **in SQL**. Which accounts a person may see,
and which fields they may write, is never decided in Python. The API's job
is to carry a user id to these functions and render what comes back.

There is one role check in Python, `founder_only` in `app/main.py`, gating
four admin endpoints. It is a coarse door, not a scoping rule. Remove it
and those endpoints become reachable by anyone signed in, but every row
they return is still filtered by the functions below, so nobody sees an
account that was not theirs. That is the test of whether authorisation
really lives in the database, and it passes.

| function | what it decides |
|---|---|
| `fn_authorized_accounts(user)` | which accounts this person may see at all |
| `fn_tracker(user)` | the tracker as that person may see it |
| `fn_my_day(user)` | their accounts that are off plan |
| `fn_write_refusal(user, account, field)` | may this person write this column |
| `fn_gate_refusal(account, field, value)` | does a dependency gate forbid it |
| `fn_search_chunks(user, vec, k, …)` | retrieval, filtered to their accounts |
| `fn_resolve_person(name, role)` | name + role → user, or nothing |
| `fn_clock()` | the single date every computed column keys off |
| `fn_next_seq(account, field)` | the next log sequence number |
| `fn_escalation_assignee(account, rule)` | a route plus an account → a real person |
| `fn_on_call(date)` | who holds the pager on a given day |
| `fn_sync_escalations()` | reconciles the escalation table against the flags |
| `fn_kpis(user)` | the dashboard, scoped |
| `fn_exposure(user)` | unconverted value by segment, scoped |

Rows a caller may not see are **never fetched**, so no phrasing of a question
and no bug in the UI can leak them.

### Role rules as enforced

- **founder** — all 60 accounts; the only role that may create accounts,
  create users, or upload files.
- **onboarding_manager** — only accounts where they are `internal_owner`.
  (Nidhi: 14.) May write any entered column on those.
- **sales_poc** — only accounts where they are `sales_poc` (Anika: 12), and
  only four columns: `pricing_stage`, `sales_last_touch`, `conversion`,
  `review_outcome`. Anything else returns *"Sales may only update the
  commercial columns."*

### Gates

9 rows in `gates`, each naming an `upstream_field` and the
`downstream_fields` refused while it is unsatisfied. Example: setting
`Dashboard Active = Yes` while WA is not live returns

> *WA Live is not satisfied: The number is approved and live. Held by Meta /
> 360dialog, SLA 48h.*

A gate **can** be forced, but it costs a written reason, which is recorded in
`gate_overrides` and surfaces as a comment next to the record in the
founder's view. A gate nobody can force gets worked around outside the
system, which is worse.

Clearing a field, or setting it to `No` / `Not Applicable` / `0`, is never
gated — only a value that asserts progress is.

### One name is not a person

Two people are called Rohan — one an onboarding manager, one a sales POC.
The tracker stores first names only, so resolution is `(name, role)`. A name
matching more than one active person resolves to **null**, not to the likelier
one. Unassigned beats wrong.

## 5. The five ways a fact gets in

Every one of them ends at `db.write_field()`, which is the only function in
the codebase that appends to the log. It refuses in three ordered ways:
**authorisation first** (telling somebody which gate is unsatisfied on an
account they cannot see is itself a leak), then the column's own type and
allowed values, then the gates.

1. **Import** — `scripts/import_tracker.py`, the original 60 accounts
   (3,222 rows at seq 1, `source='import'`).
2. **Form** — `POST /api/field`. A direct typed edit.
3. **Note** — `POST /api/note`. Free text in; Gemini returns typed proposed
   changes; a human accepts, edits or rejects each one. Nothing is written
   unreviewed.
4. **Sheet** — `POST /api/sync`. A cell differing from what we last pushed is
   a human edit.
5. **File** — `POST /api/upload`, founder only. Goes through the *same*
   proposal path as a note. A file gets no private route into the log.

### The proposal engine (`src/propose.py`)

Nine rules in the system prompt, the ones that matter:

- Only the columns listed, only the exact allowed values.
- **Silence is not evidence.** "90%" is not done.
- A verbatim quote is required for every proposal.
- A vague date ("push it a week") raises a **question**, not a date.
- An ambiguous first name raises a question.
- **A question is a success.** Asking beats guessing.

Proposals carry a confidence; `>= 0.75` and not gated marks them *suggested*,
which pre-ticks them in the UI — it does not write them. Rejected candidates
are returned as `dropped` with the reason, so a pattern of bad proposals is
visible rather than invisible.

## 6. The sheet

One tab, 60 rows × 83 columns. Entered columns occupy A..BI, computed BJ..CE.

- **Pull reads only A..BI.** A value typed into a computed column is not
  information — it is about to be overwritten.
- **The sync is incremental.** `sheet_sync` holds one jsonb row per account
  recording exactly what we last wrote. A push sends only the cells that
  differ, grouped into contiguous ranges. A no-change push writes **0 cells
  and makes 0 API calls**; a one-field change writes **1 cell**.
- `sheet_layout` remembers row and column order. The sheet is addressed by
  position, so if a row or column appears or moves, a cell diff would write
  to the wrong place — the push detects that and rewrites the whole grid.
  So does any change touching more than 30% of cells.
- **`/api/sync` pulls before it pushes.** The other order overwrites the edit
  it was about to read.
- A sheet edit a gate or a type refuses becomes **one** proposal, and the
  typed value is recorded as *acknowledged, not accepted* — so it is not
  re-raised on every subsequent sync. The push leaves that cell alone until
  somebody resolves it. Accept → the accepted value is written back. Reject →
  the next push restores the real one.

**Known property, not a bug:** Google shares a sheet as one object, so anyone
with edit access to it can change any account. Sheet writes are applied with
`system=True`, which skips authorship (the API cannot tell who typed it) but
**not** gates or type checking. Role scoping holds inside the app and not in
the sheet.

## 7. Ask (`src/ask.py`)

`POST /api/ask`. Both halves of the evidence, every time — no routing.

- **Structured half:** `fn_tracker` plus a tally of counts computed in
  Python. A model asked to total twelve accounts answered nine; counting is
  not what it is for. Every aggregate is computed over exactly the authorised
  rows and handed over as fact.
- **Prose half:** `fn_search_chunks`, cosine similarity over `chunks`,
  minimum 0.30, filtered to the caller's accounts. If the question names an
  account id the caller owns, retrieval narrows to that account.

The corpus (`src/index.py`), 4 kinds plus files:

| kind | what it is |
|---|---|
| `note` | what somebody typed at end of day, verbatim |
| `comment` | the reason beside a flag or a forced gate |
| `decision` | a gate override and its reason |
| `change` | **one sentence per accepted field change** |
| `file` | passages from a founder upload |

`change` is the one that earns its keep: *"BS-TRIAL-008 WA Status went Not
Applicable → Live on 2026-05-31, from Nidhi"* retrieves far better than the
note it came from, because the answer is already a sentence rather than a
conversation.

Every chunk carries a `digest`; `index.reindex()` is idempotent and free to
re-run. Embeddings are **1536-dimensional** (`gemini-embedding-001`) because
pgvector will not index above 2,000 dimensions. Search is currently exact
(no HNSW index) — correct at this size, and one `create index` when it isn't.

The answer carries its scope back to the caller, so *"nothing matched"* and
*"that is not yours to see"* do not look alike.

## 8. Files (`src/ingest.py`, `src/files.py`) — founder only

| input | handled by |
|---|---|
| `.txt .md` | parsed locally |
| `.srt .vtt` | parsed locally, timestamps and speakers kept |
| `.docx` | paragraphs and tables |
| `.pdf` | text layer; **only** pages without one go to vision |
| `.csv .xlsx` | rows flattened |
| audio | Gemini transcribes natively — no separate STT |
| images | Gemini vision |

A file is identified by the **sha256 of its bytes**, so the same recording
uploaded twice is a no-op. Which account a file is about is the founder's
choice, not the model's — inferring it from a recording that mentions three
brands is how a blocker lands on the wrong account. The roster of known
people is passed to the transcriber as *spelling help and a closed set*, not
as permission to assign names.

**The original file is not kept.** What is kept is its hash, its passages and
the proposals it produced.

## 9. API surface

```
POST /api/login                    password grant, proxied so the anon key
                                   never reaches the browser
GET  /api/me                       who am I, how many accounts, the clock
GET  /api/tracker                  the tracker, scoped
GET  /api/day                      my accounts that are off plan
GET  /api/attention                what needs attention, scoped
GET  /api/escalations              the open ladder queue, scoped; ?mine=true
POST /api/escalation/{id}/ack      take ownership, with an optional note
POST /api/escalation/raise         hand-raise a concern or a founder tag
POST /api/escalation/{id}/resolve  close a hand-raised rung, reason required
POST /api/oncall                   founder only: set the rota
GET  /api/dashboard                KPIs, exposure by segment, trend
GET  /api/account/{id}             one account + history + comments
                                   + pending proposals + gate overrides
POST /api/note                     free text -> proposals
POST /api/proposal/{id}            accept / edit / reject
POST /api/field                    direct edit
POST /api/comment                  comment on an account, flag or override
POST /api/sync                     pull the sheet, then push
POST /api/ask                      the chat box
POST /api/reindex                  make new writing searchable
POST /api/accounts                 founder only: create an account, assign OM
POST /api/users                    founder only: add a person
POST /api/upload                   founder only: ingest a file
GET  /api/people, /api/playbook    reference data
```

UI: `app/static/index.html`, one file, tabs **Dashboard / Escalations /
Tracker / Update**, plus **Admin** for the founder.

The order is the working day. Dashboard answers "how are we doing" and
Escalations answers "what is on fire", so they come first: those are what
somebody opening this at 9am needs before anything else, and the app lands
on Dashboard for that reason. Then the Tracker, then Update, which is the
end-of-day act, done after the rest has been read. Admin is last because it
is the founder's own screen and belongs at the end of their row; nobody
else is shown it, which matches what the API enforces anyway.

**Today is a reading of the Tracker, not a screen beside it.** The two were
separate tabs and that said they were different data. They are the same
book: one shows all of it, the other shows the slice that is asking for
something. A segmented control at the top right of the Tracker switches
between them, each side carrying its count, and the choice is remembered
while the session lasts. `trackerBook()` and `trackerToday()` stay separate
functions, because each is its own query with its own columns; `tracker()`
chooses, and `today()` is kept as a route so a link to it still lands on the
right reading.

**The playbook is behind the info mark in the header.** It is the one screen
that only ever explains, so it gets the mark reference always gets rather
than a slot in the run of tabs. It is a route like any other and carries
`data-tab`, so the mark lights when it is open and the tab bar goes dark,
which keeps the header honest about where you are.

**Who you are and signing out are one control.** They were two buttons side
by side, which implied two unrelated things. The name is now a menu holding
the signed-in address, the role, the scope and the clock, with Sign out
underneath it. Nothing else in the header can sign you out.

Two more things sit outside the tabs.

**Ask is a chat panel, not a tab.** It is mounted once on the body in
`start()` and lives behind a launcher in the bottom corner, so a question can
be asked from any screen and the conversation survives a tab change. The
panel minimises rather than closing; `ASK_HISTORY` is held in the page, so it
lasts as long as the session and no longer. Every answer still carries the
scope line and its sources, which is the part that matters: an answer with no
visible provenance is a guess.

**Uploading a file is part of Update, not a screen of its own.** A typed note
and an uploaded file are the same path - text in, proposals out, nothing
written until somebody accepts - so they share one screen and one
`#proposals` area underneath. The upload card renders for the founder only,
which is the same restriction `POST /api/upload` enforces server-side.

## 10. Current state

| | |
|---|---|
| accounts | 60 |
| users | 11 (1 founder, 5 OMs, 5 sales) |
| tracker_fields | 83 (61 entered, 22 computed) |
| account_field_log | 3,236 rows |
| gates / step owners / escalations / cadence | 9 / 20 / 7 / 7 |
| chunks indexed | 19 |
| clock | 2026-05-31 |

Supabase project `yfqxnfrkkldpyywdlrgs`, session pooler on port **5432**
(6543 breaks prepared statements). Secrets live in `.env` only; `.env.example`
carries the names and no values.

## 10a. The escalation ladder

Detection already existed as ten computed flags. What was missing was a
destination that is a person, and a record of what happened next.

```
flags (computed, recomputed on every read)
   |  fn_sync_escalations()   idempotent, called on every queue/dashboard read
   v
escalations   one row per (account, trigger) EPISODE
              opened_on / assigned_to / acknowledged_at / cleared_on
   |
   v
v_escalations_open   + age, overdue, the account, the money
```

- `escalation_routes` now carries `rung` and `assign_rule`. The rule is one
  of `internal_owner`, `sales_poc`, `on_call`, `founder`, and every branch
  falls back to the founder, because an escalation with nobody against it is
  the thing the ladder exists to end.
- **All ten flags route somewhere.** Four of them (f6..f9) had no route at
  all before, so a third of the ladder had holes in it.
- Where the playbook names a desk this workspace does not staff ("CS lead",
  "sales lead") the route resolves to the person who is actually reachable:
  a missed review call goes to that account's own sales POC.
- **Why a table and not a view.** A flag is a boolean recomputed on read, so
  the moment it first fired is lost unless something writes it down. The
  table is what makes time-to-acknowledge and time-to-clear computable at
  all; they were not measurable before, at any price.
- **Why reconcile on read and not on a schedule.** The flags are a view over
  a fold, so there is no row to hang a trigger on, and a cron would let the
  table drift from the flags between runs. Reconciling on read means the two
  can never disagree by more than one request.
- A re-fire opens a **new** episode. The partial unique index allows one open
  row per (account, trigger), so an account that goes red, green and red
  again is timed as two episodes rather than one long one.
- **Flag-backed rungs have no close button.** They clear when the condition
  clears. A dismiss button would let somebody make a red account go away
  without changing anything about it. The two rungs no flag can detect, a
  customer raising a concern and a founder being tagged, are raised and
  resolved by hand and are exempt from the sync.
- The sync **re-routes** open, unacknowledged rows when the rule resolves
  differently: a rota appearing, or an account changing owner. Acknowledged
  rows are left alone, because moving one out from under the person who said
  "mine" loses the only fact worth recording.

**Not built, on purpose: notification out.** No Slack, no email, no webhook.
An alert that pings a channel with nothing recording who picked it up
recreates the problem. Acknowledgement first; delivery is the next step, and
it has a table to write to when it arrives.

## 10b. The dashboard

`GET /api/dashboard`. Two panels, kept apart deliberately.

**Is the record true** — stale records, no forward date, expired-but-live,
contact older than 7 days. **Is the system used** — accounts on plan, unowned
blockers, open and unacknowledged escalations, median days to acknowledge,
median days to clear, value earned and unclaimed.

The first panel can be made to look good by tidying the sheet. Only the
second moves when somebody works the list. Stale falling while on-plan stays
flat means people are cleaning the record rather than fixing the accounts,
and the two panels sit side by side so that is visible in one glance.

Every KPI carries a count **and** a value at risk. Weighting by rupees is how
the largest exposure surfaces without a segment-specific process; the
exposure table under the panels is the same idea by segment.

**The trend is snapshots, not a retrospective fold.** The log can be folded
to a past date, but all 3,222 import rows carry the same `observed_on`, so a
fold to any earlier date returns nothing and to any later date returns
today's answer. There is no history to recover. `fn_snapshot_kpis()` writes
one row per KPI per clock day on read, at most once a day, and the series
builds forward. A sparkline is drawn only once there are two points.

## 11. What is verified, and how

- **The 22 computed columns: 1319 / 1320 (99.9%), 0 unexpected differences.**
  The source workbook holds formulas but no cached results, so ground truth
  was produced by recalculating it with LibreOffice headless — an
  independent formula engine. `scripts/verify_computed.py` re-runs this.
  The single difference is the documented `"Not Applicable" > 0` deviation.
- Role scoping: founder 60 / om.nidhi 14 / sales.anika 12, confirmed live.
- Every refusal path above was exercised against the running app.
- The sheet round trip: a human edit read in, a refused edit queued once,
  resolved, and written back out.
- Scale, measured by cloning accounts inside a rolled-back transaction:
  41× the data costs about 6× the time. See [SCALE.md](SCALE.md).

- **The escalation ladder and the dashboard: 54 checks, all passing.**
  `scripts/verify_escalations.py` runs against the *running app* over HTTP
  with real tokens, not against the database, because a test that called the
  SQL directly would pass even if the API forgot to pass a user id. It
  covers: queue scoping for all three roles, every one of the ten flag
  counts matching the tracker exactly, the mine filter, acknowledgement and
  its comment, acknowledgement refused across the scope boundary, resolve
  refused on an automatic rung, hand-raising with its duplicate and
  wrong-trigger refusals, a manual rung surviving a sync, the rota being
  founder-only and re-routing open rows, every dashboard figure reconciled
  against the tracker, snapshot idempotence, and both new endpoints refusing
  an anonymous caller.
- **The browser UI renders.** `scripts/render_check.mjs` extracts the page's
  script, stubs the DOM and `api()`, and runs every tab's render function
  against payloads captured from the live API, asserting no exception and no
  `undefined` / `NaN` / `[object Object]` reaching the markup. Today,
  Escalations, Dashboard, Update, Playbook, Admin and the chat panel all
  pass. It then asserts on content rather than on length: that Update
  carries both the note box and the upload card and that exactly one
  `#proposals` area exists between them, that Today does not carry the
  upload card, that the chat mounts shut with its input and scope line, and
  that an answer still renders its sources. Length alone would not have
  noticed the duplicate `#proposals` id that this caught. It then runs
  `start()` and asserts the header itself: that the tabs read Dashboard,
  Escalations, Tracker, Update, Admin in that order, that neither Today nor
  Playbook is among them, that the info mark routes to the playbook, that
  the account menu starts shut and holds the only way to sign out, and that
  the app lands on Dashboard. Ordering is the one thing a render that
  merely succeeds will not notice. Both Tracker readings are rendered and
  checked for the switch, the selected side and their own columns.
- **The header behaves.** Driven in a browser against the real CSS: the
  account menu opens and shuts, a click outside closes it, the info mark
  opens the playbook and lights while the tab bar goes dark, the Tracker
  switch moves between the two readings and remembers which one you were on
  across a tab change, and the header does not overflow.

**Still not verified: a human clicking through.** The render check proves the
functions produce correct markup from real data. Nobody has signed in and
driven the chat panel or an upload by hand.

## 11a. Deploying it

The app is stateless. Everything it knows is in Supabase; the only things
it writes to disk are `.cache`, which holds LLM responses and can be thrown
away, and a temp file during an upload that is deleted in a `finally`. So
it can run as several instances behind a load balancer without any further
work.

**Connections are pooled.** `db.connect()` keeps the signature it always
had, but it now hands out a connection from a `ConnectionPool` rather than
opening one. Opening one to Supabase costs a TCP round trip, a TLS
handshake and Postgres authentication: measured from a laptop that was
680-1430 ms, paid on every single request, and a page making three calls
paid it three times. The pool pays it once.

`max_size` is 5 and deliberately small. These connections go through the
Supabase session pooler, where a connection is held for as long as the
client holds it, and that ceiling is shared with migrations, scripts and
the SQL editor. A web service that grabs twenty locks everybody else out.
`DB_POOL_MIN` and `DB_POOL_MAX` override both.

The pool checks a connection is alive before handing it out. That costs one
extra round trip, which is around 150 ms from a laptop in India to a
Supabase project in Singapore and a couple of milliseconds from a host in
the same region. It is worth it either way: a pooled connection outlives
the request that used it, so without the check a network blip surfaces to
somebody as an error they cannot act on.

**`/healthz` touches the database.** A process that is up and cannot reach
Postgres is not healthy, it is only running, and a health check that says
otherwise will keep a broken instance in the load balancer.

**Everything is pinned.** `requirements.txt` holds exact versions and
`.python-version` holds 3.14.5. An unpinned requirement means the thing
deployed in three months is not the thing that was tested.

**`render.yaml` declares the service**, so the setup is a file to read
rather than a sequence of clicks to remember. Region is Singapore because
the Supabase project is in `ap-southeast-1` and every request makes at
least one round trip to it. Every secret is `sync: false`: Render asks for
the value once and stores it, and no value is ever written into the file.

The six to set are `SUPABASE_DB_URL` (session pooler, port 5432, not
6543), `SUPABASE_URL`, `SUPABASE_ANON_KEY`, `GEMINI_API_KEY`, and for the
sheet `GOOGLE_SA_JSON` and `SHEET_ID`. Without the last two the app runs
and only Sync sheet stops working. `DEMO_PASSWORD` is not among them: it is
used by the verification scripts, not by the app.

`GOOGLE_SA_JSON` takes either a path to the service-account key or the key
itself. A path is convenient on a laptop, where the file sits in a folder,
and useless on a host, where there is no folder and the only way to hand a
secret to the process is an environment variable. `sheets.service()` reads
the value, treats it as JSON if it starts with a brace and as a path
otherwise, and says which it decided when neither works.

Docker was considered and deferred. It would buy reproducibility, which
pinning already buys more cheaply, and it buys nothing on scale here
because the app is already stateless. What limits scale is measured in
[SCALE.md](SCALE.md) and is database-shaped.

## 12. What is not built

- **No company branding.** The UI is deliberately neutral; all colour and
  type live in one `:root` block in `index.html`.
- **No automatic sync.** `/api/sync` is a button. There is no polling and no
  webhook, by choice — Google allows 60 writes per minute per user.
- `fn_tracker` computes all 83 columns for every account and then filters.
  One OM's 14 rows therefore get slower as other people's accounts arrive
  (207 ms → 812 ms at 41×). The fix is pushing the authorisation filter
  underneath the CTEs in `sql/020_computed.sql`. This is the **first thing to
  do** above a few hundred accounts.
- `evidence_spans` / `entity_evidence` exist in the schema and are unused.
  Chunks carry `source_ref` text instead, which is enough today.
- No tests directory. Verification is the scripts in `scripts/`.

## 13. Running it

```
python -m uvicorn app.main:app --port 8010
```

Needs `.env` (see `.env.example` and [SETUP.md](SETUP.md)):
`SUPABASE_DB_URL`, `SUPABASE_URL`, `SUPABASE_ANON_KEY`, `DEMO_PASSWORD`,
`GEMINI_API_KEY`, `GOOGLE_SA_JSON`, `SHEET_ID`.

`db.migrate()` applies every file in `sql/` in filename order and is safe to
re-run. `scripts/seed_auth_users.py` gives everyone in `users` a login.

**Never hardcode a key.** No Supabase service key, database password or LLM
key belongs in source or in Git.
