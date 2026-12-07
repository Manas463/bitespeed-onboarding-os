"""
The web app. One engine, three doors: this, the CLI, and later the sheet.

Which accounts you may see, and which fields you may write, are decided in
SQL: fn_authorized_accounts and fn_write_refusal. A bug here cannot widen
what somebody sees, because this layer was never the thing deciding. Its
job is to carry a user id to those functions and render what comes back.

The one exception is founder_only below, a coarse gate on four admin
endpoints. It is not a scoping rule: remove it and those endpoints open up,
but every row they return is still filtered by the SQL above.
"""
from __future__ import annotations

import contextlib
import pathlib
import time
from typing import Any

import httpx
from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from src import db, propose                      # noqa: E402
from src.config import ROOT, load                # noqa: E402

# Warm the connection pool before the first request rather than during it.
# On a host this is the difference between the first person to open the app
# waiting a second and not noticing anything.
@contextlib.asynccontextmanager
async def lifespan(_: FastAPI):
    db.pool()
    yield
    db.pool().close()


app = FastAPI(title="Onboarding OS", lifespan=lifespan)
STATIC = pathlib.Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=STATIC), name="static")


# What the host polls to decide whether this instance is alive. It touches
# the database, because a process that is up and cannot reach Postgres is
# not healthy, it is just running.
@app.get("/healthz")
async def healthz() -> dict:
    with db.connect() as conn:
        return {"ok": True, "clock": str(db.clock(conn))}

# Token -> (user row, expiry). Supabase is asked once per token per minute
# rather than on every request; the ROLE is still read from our own database
# every time, so a change of role or of account ownership takes effect at once.
_tokens: dict[str, tuple[dict, float]] = {}


class Principal(BaseModel):
    user_id: str
    email: str
    full_name: str
    role: str


async def principal(request: Request) -> Principal:
    auth = request.headers.get("authorization", "")
    if not auth.startswith("Bearer "):
        raise HTTPException(401, "Sign in first")
    token = auth[7:]

    hit = _tokens.get(token)
    if hit and hit[1] > time.time():
        email = hit[0]["email"]
    else:
        s = load()
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.get(f"{s.auth_base}/user",
                            headers={"apikey": s.supabase_anon_key,
                                     "Authorization": f"Bearer {token}"})
        if r.status_code != 200:
            raise HTTPException(401, "Session expired, sign in again")
        email = r.json().get("email", "")
        _tokens[token] = ({"email": email}, time.time() + 60)

    with db.connect() as conn:
        row = db.one(conn, """
            select user_id, email, full_name, role
              from users where email = %s and is_active
        """, (email,))
    if not row:
        raise HTTPException(403, f"{email} has no role in this workspace")
    return Principal(user_id=str(row["user_id"]), email=row["email"],
                     full_name=row["full_name"], role=row["role"])


def founder_only(p: Principal) -> None:
    if p.role != "founder":
        raise HTTPException(403, "Only the founder can do that")


# ---------------------------------------------------------------- auth
class LoginBody(BaseModel):
    email: str
    password: str


@app.post("/api/login")
async def login(body: LoginBody) -> dict[str, Any]:
    """Proxy the password grant so the anon key never reaches the browser."""
    s = load()
    if not s.supabase_anon_key:
        raise HTTPException(500, "SUPABASE_ANON_KEY is not set - see docs/SETUP.md")
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.post(f"{s.auth_base}/token", params={"grant_type": "password"},
                         headers={"apikey": s.supabase_anon_key,
                                  "Content-Type": "application/json"},
                         json={"email": body.email, "password": body.password})
    if r.status_code != 200:
        raise HTTPException(401, (r.json() or {}).get("error_description")
                            or "Invalid credentials")
    tok = r.json()
    return {"access_token": tok["access_token"], "expires_in": tok.get("expires_in")}


@app.get("/api/me")
async def me(p: Principal = Depends(principal)) -> dict[str, Any]:
    with db.connect() as conn:
        n = db.one(conn, """
            select count(*) as n from fn_authorized_accounts(%s)
        """, (p.user_id,))["n"]
        clock = db.clock(conn)
    return {**p.model_dump(), "accounts": n, "clock": str(clock)}


# ---------------------------------------------------------------- reading
@app.get("/api/tracker")
async def tracker(p: Principal = Depends(principal)) -> dict[str, Any]:
    with db.connect() as conn:
        rows = db.tracker(conn, p.user_id)
        fields = db.all_(conn, """
            select field_key, header, data_type, enum_values, is_computed, ordinal
              from tracker_fields order by ordinal
        """)
    return {"rows": rows, "fields": fields}


@app.get("/api/day")
async def day(p: Principal = Depends(principal)) -> dict[str, Any]:
    with db.connect() as conn:
        rows = db.my_day(conn, p.user_id)
        total = db.one(conn, "select count(*) as n from fn_authorized_accounts(%s)",
                       (p.user_id,))["n"]
    return {"rows": rows, "total": total, "on_plan": total - len(rows)}


@app.get("/api/attention")
async def attention(p: Principal = Depends(principal)) -> dict[str, Any]:
    with db.connect() as conn:
        rows = db.all_(conn, """
            select a.*, u.full_name as owner
              from v_attention a
              left join users u on u.user_id = a.internal_owner_id
             where a.account_id in (select account_id from fn_authorized_accounts(%s))
             order by a.priority, a.account_id
        """, (p.user_id,))
    return {"rows": rows}


@app.get("/api/account/{account_id}")
async def account(account_id: str, p: Principal = Depends(principal)) -> dict[str, Any]:
    with db.connect() as conn:
        row = db.account(conn, p.user_id, account_id)
        if not row:
            raise HTTPException(404, "No such account, or not yours")
        return {
            "account": row,
            "history": db.history(conn, account_id),
            "comments": db.all_(conn, """
                select c.*, u.full_name as author, u.role as author_role
                  from comments c join users u on u.user_id = c.author_id
                 where c.account_id = %s order by c.created_at desc
            """, (account_id,)),
            "proposals": db.all_(conn, """
                select p.*, f.header
                  from change_proposals p
                  join tracker_fields f on f.field_key = p.field_key
                 where p.account_id = %s and p.status = 'pending'
                 order by p.created_at
            """, (account_id,)),
            "overrides": db.all_(conn, """
                select o.*, u.full_name as author
                  from gate_overrides o join users u on u.user_id = o.author_id
                 where o.account_id = %s order by o.created_at desc
            """, (account_id,)),
        }


# ---------------------------------------------------------------- writing
class NoteBody(BaseModel):
    account_id: str
    text: str


@app.post("/api/note")
async def note(body: NoteBody, p: Principal = Depends(principal)) -> dict[str, Any]:
    """An end-of-day update. Produces proposals; changes nothing by itself."""
    with db.connect() as conn:
        if not db.account(conn, p.user_id, body.account_id):
            raise HTTPException(403, "Not your account")
        n = db.one(conn, """
            insert into notes (account_id, author_id, body, kind, occurred_on)
            values (%s, %s, %s, 'eod', fn_clock()) returning note_id
        """, (body.account_id, p.user_id, body.text))
        conn.commit()
        out = propose.propose(conn, account_id=body.account_id, text=body.text,
                              author_id=p.user_id, source="note",
                              source_ref=str(n["note_id"]))
    return out


class ResolveBody(BaseModel):
    accept: bool
    value: str | None = None
    override_gate_reason: str | None = None


@app.post("/api/proposal/{proposal_id}")
async def resolve(proposal_id: str, body: ResolveBody,
                  p: Principal = Depends(principal)) -> dict[str, Any]:
    with db.connect() as conn:
        try:
            return propose.resolve(conn, proposal_id=proposal_id, user_id=p.user_id,
                                   accept=body.accept, value=body.value,
                                   override_gate_reason=body.override_gate_reason)
        except db.Refused as exc:
            raise HTTPException(422, str(exc)) from None


class FieldBody(BaseModel):
    account_id: str
    field_key: str
    value: str | None = None
    override_gate_reason: str | None = None


@app.post("/api/field")
async def set_field(body: FieldBody, p: Principal = Depends(principal)) -> dict[str, Any]:
    """Direct edit. Same door, same refusals, as an accepted proposal."""
    with db.connect() as conn:
        try:
            row = db.write_field(
                conn, account_id=body.account_id, field=body.field_key,
                value=body.value, author_id=p.user_id, source="form",
                override_gate_reason=body.override_gate_reason)
        except db.Refused as exc:
            # 422 rather than 403: the caller may well be allowed to do this
            # once a gate upstream is satisfied, and the message says which.
            raise HTTPException(422, str(exc)) from None
    return {"ok": True, "seq": row["seq"]}


class CommentBody(BaseModel):
    account_id: str
    body: str
    subject_type: str = "account"
    subject_ref: str | None = None


@app.post("/api/comment")
async def comment(body: CommentBody, p: Principal = Depends(principal)) -> dict[str, Any]:
    with db.connect() as conn:
        if not db.account(conn, p.user_id, body.account_id):
            raise HTTPException(403, "Not your account")
        conn.execute("""
            insert into comments (account_id, subject_type, subject_ref, author_id, body)
            values (%s, %s, %s, %s, %s)
        """, (body.account_id, body.subject_type, body.subject_ref, p.user_id, body.body))
        conn.commit()
    return {"ok": True}


# ---------------------------------------------------------------- founder only
class NewAccount(BaseModel):
    account_id: str
    brand: str
    segment: str | None = None
    plan: str | None = None
    plan_value: str | None = None
    trial_start: str | None = None
    internal_owner: str
    sales_poc: str | None = None


@app.post("/api/accounts")
async def create_account(body: NewAccount, p: Principal = Depends(principal)) -> dict[str, Any]:
    founder_only(p)
    with db.connect() as conn:
        if db.one(conn, "select 1 as x from accounts where account_id = %s",
                  (body.account_id,)):
            raise HTTPException(409, f"{body.account_id} already exists")
        om = db.one(conn, "select fn_resolve_person(%s, 'onboarding_manager') as id",
                    (body.internal_owner,))["id"]
        if not om:
            raise HTTPException(422, f"No onboarding manager called {body.internal_owner}")
        sales = None
        if body.sales_poc:
            sales = db.one(conn, "select fn_resolve_person(%s, 'sales_poc') as id",
                           (body.sales_poc,))["id"]
        conn.execute("""
            insert into accounts (account_id, internal_owner_id, sales_poc_id, created_by)
            values (%s, %s, %s, %s)
        """, (body.account_id, om, sales, p.user_id))
        conn.commit()

        written = []
        for key, val in (("brand", body.brand), ("segment", body.segment),
                         ("plan", body.plan), ("plan_value", body.plan_value),
                         ("trial_start", body.trial_start),
                         ("internal_owner", body.internal_owner),
                         ("sales_poc", body.sales_poc)):
            if val:
                db.write_field(conn, account_id=body.account_id, field=key,
                               value=val, author_id=p.user_id, source="form",
                               note="Account created")
                written.append(key)
    return {"ok": True, "account_id": body.account_id, "fields_set": written}


class NewUser(BaseModel):
    full_name: str
    email: str
    role: str


@app.post("/api/users")
async def create_user(body: NewUser, p: Principal = Depends(principal)) -> dict[str, Any]:
    founder_only(p)
    if body.role not in ("founder", "onboarding_manager", "sales_poc"):
        raise HTTPException(422, "Unknown role")
    with db.connect() as conn:
        conn.execute("""
            insert into users (email, full_name, role) values (%s, %s, %s)
            on conflict (email) do update set full_name = excluded.full_name,
                                              role = excluded.role
        """, (body.email, body.full_name, body.role))
        conn.commit()
    return {"ok": True, "note": "Run scripts/seed_auth_users.py to give them a password"}


@app.get("/api/people")
async def people(p: Principal = Depends(principal)) -> dict[str, Any]:
    with db.connect() as conn:
        rows = db.all_(conn, """
            select u.user_id, u.full_name, u.email, u.role,
                   (select count(*) from accounts a
                     where a.internal_owner_id = u.user_id
                        or a.sales_poc_id = u.user_id) as accounts
              from users u where u.is_active order by u.role, u.full_name
        """)
    return {"rows": rows}


@app.get("/api/playbook")
async def playbook(p: Principal = Depends(principal)) -> dict[str, Any]:
    with db.connect() as conn:
        return {
            "gates": db.all_(conn, "select * from gates order by gate"),
            "step_owners": db.all_(conn, "select * from step_owners order by step"),
            "escalations": db.all_(conn,
                "select * from escalation_routes order by rung nulls last"),
            "cadence": db.all_(conn, "select * from cadence_rules"),
            "on_call": db.all_(conn, """
                select o.on_call_id, o.starts_on, o.ends_on, o.note,
                       u.full_name, u.role,
                       (o.on_call_id = (select on_call_id from on_call
                                         where fn_clock() between starts_on and ends_on
                                         order by created_at desc limit 1)) as current
                  from on_call o join users u on u.user_id = o.user_id
                 order by o.starts_on desc limit 20
            """),
        }


# ---------------------------------------------------------------- escalations
# The ladder. Detection already existed as ten computed flags; what was
# missing was a destination that is a person, and a record of what happened
# next. Everything below reads or writes `escalations`, which fn_sync keeps
# reconciled with the flags.
#
# Scope is the same fn_authorized_accounts as everywhere else. An on-call who
# is also an onboarding manager sees escalations routed to them only on
# accounts they may see; routing never widens visibility.

@app.get("/api/escalations")
async def escalations(mine: bool = False,
                      p: Principal = Depends(principal)) -> dict[str, Any]:
    """The open queue. `mine=true` narrows it to what is assigned to me."""
    with db.connect() as conn:
        db.one(conn, "select * from fn_sync_escalations()")
        conn.commit()
        rows = db.all_(conn, """
            select * from v_escalations_open
             where account_id in (select account_id from fn_authorized_accounts(%s))
               and (%s is false or assigned_to = %s)
             order by rung, age_days desc, plan_value desc nulls last
        """, (p.user_id, mine, p.user_id))
        tally = db.one(conn, """
            select count(*) as open,
                   count(*) filter (where acknowledged_at is null) as unacknowledged,
                   count(*) filter (where assigned_to = %s)        as mine,
                   count(*) filter (where overdue)                 as overdue,
                   coalesce(sum(plan_value), 0)                    as value_at_risk
              from v_escalations_open
             where account_id in (select account_id from fn_authorized_accounts(%s))
        """, (p.user_id, p.user_id))
        on_call = db.one(conn, """
            select u.full_name from users u where u.user_id = fn_on_call()
        """)
    return {"rows": rows, "tally": tally,
            "on_call": (on_call or {}).get("full_name")}


class AckBody(BaseModel):
    note: str | None = None


@app.post("/api/escalation/{escalation_id}/ack")
async def ack(escalation_id: str, body: AckBody,
              p: Principal = Depends(principal)) -> dict[str, Any]:
    """
    Take ownership. Anyone who can see the account may acknowledge, including
    somebody it was not routed to - a rung that only its assignee can clear
    stalls the moment that person is on leave, and the record says who
    actually picked it up either way.
    """
    with db.connect() as conn:
        row = db.one(conn, """
            select e.* from escalations e
             where e.escalation_id = %s
               and e.account_id in (select account_id from fn_authorized_accounts(%s))
        """, (escalation_id, p.user_id))
        if not row:
            raise HTTPException(404, "No such escalation, or not yours")
        if row["acknowledged_at"] is None:
            conn.execute("""
                update escalations set acknowledged_at = now(), acknowledged_by = %s
                 where escalation_id = %s
            """, (p.user_id, escalation_id))
        if (body.note or "").strip():
            conn.execute("""
                insert into comments (account_id, subject_type, subject_ref, author_id, body)
                values (%s, 'flag', %s, %s, %s)
            """, (row["account_id"], row["trigger_key"], p.user_id, body.note.strip()))
        conn.commit()
    return {"ok": True}


class RaiseBody(BaseModel):
    account_id: str
    trigger_key: str
    note: str | None = None


# The two rungs no flag can detect. A customer sounding unhappy on a call and
# a founder being tagged in a customer group are both reported by a person,
# so they are raised by hand and cleared by hand.
MANUAL_TRIGGERS = {"customer_concern", "founder_tagged"}


@app.post("/api/escalation/raise")
async def raise_escalation(body: RaiseBody,
                           p: Principal = Depends(principal)) -> dict[str, Any]:
    if body.trigger_key not in MANUAL_TRIGGERS:
        raise HTTPException(
            422, f"{body.trigger_key} is detected automatically and cannot be "
                 f"raised by hand. Raise one of: {', '.join(sorted(MANUAL_TRIGGERS))}")
    with db.connect() as conn:
        if not db.account(conn, p.user_id, body.account_id):
            raise HTTPException(404, "No such account, or not yours")
        row = db.one(conn, """
            insert into escalations
              (account_id, trigger_key, label, rung, opened_on, assigned_to,
               manual, raised_by, note)
            select %s, r.trigger_key, r.label, r.rung, fn_clock(),
                   fn_escalation_assignee(%s, r.assign_rule), true, %s, %s
              from escalation_routes r where r.trigger_key = %s
            on conflict do nothing
            returning escalation_id
        """, (body.account_id, body.account_id, p.user_id,
              (body.note or "").strip() or None, body.trigger_key))
        if not row:
            raise HTTPException(409, "That is already open on this account")
        if (body.note or "").strip():
            conn.execute("""
                insert into comments (account_id, subject_type, subject_ref, author_id, body)
                values (%s, 'flag', %s, %s, %s)
            """, (body.account_id, body.trigger_key, p.user_id, body.note.strip()))
        conn.commit()
    return {"ok": True, "escalation_id": str(row["escalation_id"])}


class ResolveBody(BaseModel):
    reason: str


@app.post("/api/escalation/{escalation_id}/resolve")
async def resolve(escalation_id: str, body: ResolveBody,
                  p: Principal = Depends(principal)) -> dict[str, Any]:
    """
    Close a hand-raised rung. A flag-backed escalation has no close button on
    purpose: it clears when the condition that caused it clears, and offering
    a button would let somebody dismiss a red account without changing
    anything about it.
    """
    if not body.reason.strip():
        raise HTTPException(422, "Say what resolved it")
    with db.connect() as conn:
        row = db.one(conn, """
            select * from escalations
             where escalation_id = %s and cleared_on is null
               and account_id in (select account_id from fn_authorized_accounts(%s))
        """, (escalation_id, p.user_id))
        if not row:
            raise HTTPException(404, "No such open escalation, or not yours")
        if not row["manual"]:
            raise HTTPException(
                422, "This one clears itself when the flag clears. Fix the "
                     "account rather than the escalation.")
        conn.execute("""
            update escalations
               set cleared_on = fn_clock(), cleared_at = now(), cleared_reason = %s
             where escalation_id = %s
        """, (body.reason.strip(), escalation_id))
        conn.execute("""
            insert into comments (account_id, subject_type, subject_ref, author_id, body)
            values (%s, 'flag', %s, %s, %s)
        """, (row["account_id"], row["trigger_key"], p.user_id,
              f"Resolved: {body.reason.strip()}"))
        conn.commit()
    return {"ok": True}


class OnCallBody(BaseModel):
    user_id: str
    starts_on: str
    ends_on: str
    note: str | None = None


@app.post("/api/oncall")
async def set_on_call(body: OnCallBody,
                      p: Principal = Depends(principal)) -> dict[str, Any]:
    """
    Founder only. Overlapping cover is allowed and the most recent insert
    wins, so fixing a rota is an insert rather than an argument about which
    row to delete.
    """
    founder_only(p)
    with db.connect() as conn:
        try:
            conn.execute("""
                insert into on_call (user_id, starts_on, ends_on, note)
                values (%s, %s, %s, %s)
            """, (body.user_id, body.starts_on, body.ends_on, body.note))
            conn.commit()
        except Exception as exc:
            raise HTTPException(422, str(exc).split("\n")[0]) from None
    return {"ok": True}


# ---------------------------------------------------------------- dashboard
@app.get("/api/dashboard")
async def dashboard(p: Principal = Depends(principal)) -> dict[str, Any]:
    """
    The KPIs, scoped like everything else, plus whatever trend has
    accumulated. The snapshot is taken on read, at most once per clock day,
    so the series builds without a scheduler.
    """
    with db.connect() as conn:
        db.one(conn, "select * from fn_sync_escalations()")
        db.one(conn, "select fn_snapshot_kpis() as n")
        conn.commit()
        kpis = db.all_(conn, "select * from fn_kpis(%s)", (p.user_id,))
        exposure = db.all_(conn, "select * from fn_exposure(%s)", (p.user_id,))
        trend = db.all_(conn, """
            select kpi_key, as_of, n, value from kpi_snapshots
             where as_of >= fn_clock() - 30 order by kpi_key, as_of
        """)
        clock = db.clock(conn)
    return {"kpis": kpis, "exposure": exposure, "trend": trend,
            "clock": str(clock), "scope": p.role}


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


# ---------------------------------------------------------------- the sheet
@app.post("/api/sync")
async def sync(p: Principal = Depends(principal)) -> dict[str, Any]:
    """
    Reconcile with the sheet: read human edits in, then write our state out.

    Pull first, deliberately. A push that ran first would overwrite the very
    edit it was about to read.

    Anyone signed in may run this. It is not a privileged action: the sheet
    is one shared object, and what a pull applies is already constrained by
    the gates and the column types, not by who pressed the button.
    """
    from src import sheets
    with db.connect() as conn:
        pulled = sheets.pull(conn)
    with db.connect() as conn:          # the pooler drops a connection held
        pushed = sheets.push(conn)      # across a large write
    return {"pulled": pulled, "pushed": pushed}


# ---------------------------------------------------------------- ask
class AskBody(BaseModel):
    question: str


@app.post("/api/ask")
async def ask(body: AskBody, p: Principal = Depends(principal)) -> dict[str, Any]:
    """
    Anyone may ask; what they get back is scoped in SQL, not in the prompt.

    Note the absence of a role check here. Adding one would be the second
    place scope is decided, and the second place is where the two disagree.
    """
    from src import ask as ask_mod
    with db.connect() as conn:
        return ask_mod.ask(conn, user_id=p.user_id, question=body.question)


@app.post("/api/reindex")
async def reindex(p: Principal = Depends(principal)) -> dict[str, Any]:
    """Make everything written since the last run searchable. Idempotent."""
    from src import index
    with db.connect() as conn:
        return index.reindex(conn)


# ---------------------------------------------------------------- files
@app.post("/api/upload")
async def upload(request: Request, p: Principal = Depends(principal)) -> dict[str, Any]:
    """
    Founder only, as agreed. A call recording, a deck, a signed SOW.

    The file is written to a temporary path and deleted afterwards: what is
    kept is its hash, its passages and the proposals it produced. Storing the
    original would mean deciding who may download it later, which is a
    different question from who may read what it says.
    """
    founder_only(p)
    from fastapi import UploadFile
    form = await request.form()
    f: UploadFile = form["file"]              # type: ignore[assignment]
    account_id = str(form.get("account_id", "")).strip()
    if not account_id:
        raise HTTPException(422, "Which account is this file about?")

    import tempfile
    from src import files as files_mod
    suffix = pathlib.Path(f.filename or "upload.bin").suffix
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(await f.read())
        tmp_path = pathlib.Path(tmp.name)
    try:
        with db.connect() as conn:
            if not db.account(conn, p.user_id, account_id):
                raise HTTPException(404, "No such account")
            return files_mod.ingest_file(
                conn, path=tmp_path, account_id=account_id,
                uploaded_by=p.user_id, filename=f.filename)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    finally:
        tmp_path.unlink(missing_ok=True)
