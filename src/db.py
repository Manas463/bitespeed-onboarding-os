"""
Database access, and the one function that writes a field.

Everything that changes an account goes through `write_field`. It is the only
place that appends to the log, and it refuses in three ways before it does:
the caller may not write that field, a gate is unsatisfied, or the value is
not one the column allows. Having a single door is what makes those checks
mean anything.
"""
from __future__ import annotations

import atexit
import contextlib
import os
from typing import Any, Iterator

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .config import ROOT, load


class Refused(Exception):
    """A write the system declined, with the reason a person should see."""


# ---------------------------------------------------------------- the pool
# Opening a connection to Supabase costs most of a second: a TCP round trip,
# a TLS handshake and Postgres authentication, every time. Measured from a
# laptop it was 680-1430 ms, and a page that makes three calls paid it three
# times. None of that work is about the query.
#
# So connections are kept and handed out. `connect()` keeps the signature it
# always had, so nothing that calls it had to change.
#
# min_size is 1, not 0: the first visitor should not be the one who pays for
# the pool warming up. max_size is deliberately small. These go through the
# Supabase session pooler, where a connection is held for as long as the
# client holds it, and the ceiling there is shared with every other client
# of the project - migrations, scripts, the SQL editor. A web service that
# grabs twenty is a web service that locks everyone else out.
_pool: ConnectionPool | None = None


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(
            load().db_url,
            min_size=int(os.environ.get("DB_POOL_MIN", "1")),
            max_size=int(os.environ.get("DB_POOL_MAX", "5")),
            kwargs={"row_factory": dict_row},
            # A pooled connection outlives the request that used it, so it
            # can be handed out dead after a network blip or a Supabase
            # restart. Checking costs one round trip and saves an error the
            # person reading the screen cannot act on.
            check=ConnectionPool.check_connection,
            max_idle=300,
            open=True,
        )
    return _pool


@atexit.register
def _close_pool() -> None:
    if _pool is not None:
        _pool.close()


@contextlib.contextmanager
def connect() -> Iterator[psycopg.Connection]:
    with pool().connection() as conn:
        yield conn


def clock(conn: psycopg.Connection) -> Any:
    return conn.execute("select fn_clock() as d").fetchone()["d"]


def one(conn: psycopg.Connection, sql: str, params: tuple = ()) -> dict | None:
    return conn.execute(sql, params).fetchone()


def all_(conn: psycopg.Connection, sql: str, params: tuple = ()) -> list[dict]:
    return conn.execute(sql, params).fetchall()


# ---------------------------------------------------------------- reading
def tracker(conn: psycopg.Connection, user_id: str) -> list[dict]:
    """The tracker as this user is allowed to see it. Never a raw select."""
    return all_(conn, "select * from fn_tracker(%s) order by account_id", (user_id,))


def my_day(conn: psycopg.Connection, user_id: str) -> list[dict]:
    return all_(conn, "select * from fn_my_day(%s)", (user_id,))


def account(conn: psycopg.Connection, user_id: str, account_id: str) -> dict | None:
    return one(conn, """
        select * from fn_tracker(%s) where account_id = %s
    """, (user_id, account_id))


def history(conn: psycopg.Connection, account_id: str, field: str | None = None) -> list[dict]:
    """Every value this account has ever held, newest first."""
    return all_(conn, """
        select l.field_key, f.header, l.seq, l.value, l.observed_on,
               l.source, l.source_ref, l.note, l.confidence, l.rationale,
               u.full_name as author, l.created_at
          from account_field_log l
          join tracker_fields f on f.field_key = l.field_key
          left join users u on u.user_id = l.author_id
         where l.account_id = %s
           and (%s::text is null or l.field_key = %s)
         order by l.created_at desc, l.seq desc
    """, (account_id, field, field))


def field_spec(conn: psycopg.Connection, field: str) -> dict | None:
    return one(conn, "select * from tracker_fields where field_key = %s", (field,))


# ---------------------------------------------------------------- writing
def write_field(
    conn: psycopg.Connection,
    *,
    account_id: str,
    field: str,
    value: str | None,
    author_id: str | None,
    source: str = "form",
    system: bool = False,
    source_ref: str | None = None,
    note: str | None = None,
    confidence: float | None = None,
    rationale: str | None = None,
    override_gate_reason: str | None = None,
) -> dict:
    """
    Append one field change. Raises Refused rather than writing a bad row.

    The order of the checks matters. Authorisation first, because telling
    somebody which gate is unsatisfied on an account they cannot see is itself
    a leak.
    """
    # `system` is for writes with no signed-in author: today that means an
    # edit typed into the Google Sheet, where Google's own sharing is the
    # access control and the API cannot tell us who typed it. The consequence
    # is worth being clear about: ANYONE WITH EDIT ACCESS TO THE SHEET CAN
    # CHANGE ANY ACCOUNT, including ones they would not see in the app. Role
    # scoping holds inside the app; the sheet is shared as one object.
    # Gates and value checking below still apply - this skips authorship, not
    # correctness.
    if not system:
        refusal = one(conn, "select fn_write_refusal(%s, %s, %s) as r",
                      (author_id, account_id, field))["r"]
        if refusal:
            raise Refused(refusal)

    spec = field_spec(conn, field)
    if not spec:
        raise Refused(f"There is no column called {field!r}")
    if spec["is_computed"]:
        raise Refused(
            f"{spec['header']} is computed from other columns and cannot be set "
            f"directly. Change what it depends on instead.")

    value = _coerce(spec, value)

    gate = one(conn, "select fn_gate_refusal(%s, %s, %s) as r",
               (account_id, field, value))["r"]
    if gate and not override_gate_reason:
        raise Refused(gate)

    seq = one(conn, "select fn_next_seq(%s, %s) as n", (account_id, field))["n"]
    row = one(conn, """
        insert into account_field_log
          (account_id, field_key, seq, value, observed_on, source, source_ref,
           author_id, note, confidence, rationale)
        values (%s, %s, %s, %s, fn_clock(), %s, %s, %s, %s, %s, %s)
        returning log_id, seq
    """, (account_id, field, seq, value, source, source_ref, author_id,
          note, confidence, rationale))

    if gate and override_gate_reason:
        # An override is allowed, but it is recorded against the account and
        # shows up beside the record in the founder's report. A gate nobody
        # can force gets worked around outside the system, which is worse.
        gate_name = gate.split(" is not satisfied")[0]
        conn.execute("""
            insert into gate_overrides (account_id, gate, field_key, reason, author_id)
            values (%s, %s, %s, %s, %s)
        """, (account_id, gate_name, field, override_gate_reason, author_id))
        conn.execute("""
            insert into comments (account_id, subject_type, subject_ref, author_id, body)
            values (%s, 'gate_override', %s, %s, %s)
        """, (account_id, field, author_id,
              f"Gate forced ({gate_name}): {override_gate_reason}"))

    # Keep the two denormalised owner columns in step with the log.
    if field in ("internal_owner", "sales_poc"):
        role = "onboarding_manager" if field == "internal_owner" else "sales_poc"
        col = "internal_owner_id" if field == "internal_owner" else "sales_poc_id"
        conn.execute(
            f"update accounts set {col} = fn_resolve_person(%s, %s) where account_id = %s",
            (value, role, account_id))

    conn.commit()
    return row


def _coerce(spec: dict, value: str | None) -> str | None:
    """
    Check the value against what the column allows, and normalise it.

    An enum column exists because somebody decided those are the only states.
    Accepting a sixth one quietly is how a tracker stops meaning anything.
    """
    if value is None:
        return None
    v = str(value).strip()
    if v == "":
        return None

    t = spec["data_type"]
    if t == "yesno":
        low = v.lower()
        mapped = {"yes": "Yes", "y": "Yes", "true": "Yes",
                  "no": "No", "n": "No", "false": "No",
                  "not applicable": "Not Applicable", "n/a": "Not Applicable",
                  "na": "Not Applicable"}.get(low)
        if not mapped:
            raise Refused(f"{spec['header']} takes Yes, No or Not Applicable - not {v!r}")
        return mapped

    if t in ("numeric", "numeric_na"):
        if t == "numeric_na" and v.lower() in ("not applicable", "n/a", "na"):
            return "Not Applicable"
        try:
            f = float(v)
        except ValueError:
            raise Refused(f"{spec['header']} is a number, and {v!r} is not one") from None
        return str(int(f)) if f.is_integer() else str(f)

    if t == "date":
        import datetime as dt
        for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d %b %Y", "%d %B %Y"):
            try:
                return dt.datetime.strptime(v, fmt).date().isoformat()
            except ValueError:
                continue
        raise Refused(f"{spec['header']} is a date. Use YYYY-MM-DD, not {v!r}")

    if t == "enum" and spec["enum_values"]:
        for allowed in spec["enum_values"]:
            if allowed.lower() == v.lower():
                return allowed
        raise Refused(
            f"{spec['header']} must be one of: {', '.join(spec['enum_values'])}")

    return v


# ---------------------------------------------------------------- migrations
def migrate() -> list[str]:
    """Apply every .sql file in sql/, in filename order."""
    applied = []
    with connect() as conn:
        for path in sorted((ROOT / "sql").glob("*.sql")):
            conn.execute(path.read_text())
            conn.commit()
            applied.append(path.name)
    return applied
