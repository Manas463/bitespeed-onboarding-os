"""
Free text in, proposed column changes out.

What it does NOT do is write anything. It produces proposals with a quote, a
confidence and a reason; a person accepts, edits or rejects each one. That
review is the point rather than an obstacle - it is where the system stops
having to be right on its own.

The model is given: the account's current values, the columns it may touch,
and the exact values each column accepts. It is not given SQL, a schema, or
the ability to invent a column.
"""
from __future__ import annotations

from typing import Any

import psycopg

from . import db, llm

SCHEMA = {
    "type": "object",
    "properties": {
        "changes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "field_key": {"type": "string"},
                    "proposed_value": {"type": "string"},
                    "quote": {"type": "string"},
                    "confidence": {"type": "number"},
                    "rationale": {"type": "string"},
                },
                "required": ["field_key", "proposed_value", "quote",
                             "confidence", "rationale"],
            },
        },
        "questions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "about": {"type": "string"},
                    "question": {"type": "string"},
                },
                "required": ["about", "question"],
            },
        },
    },
    "required": ["changes", "questions"],
}

SYSTEM = """\
You read an update written by an onboarding manager about one customer account
and decide which tracker columns it changes.

Rules, in order of importance:

1. Only propose a column from the list below. Never invent one.
2. The value must be exactly one of the allowed values for that column. For a
   Yes/No column that is Yes, No or Not Applicable - nothing else.
3. Propose a change ONLY if the update actually says it. Silence is not
   evidence. If a column is not mentioned, it does not change.
4. "Almost done", "nearly there", "90%" are NOT done. Completion is only
   completion when it is stated.
5. Every change carries a verbatim quote from the update - the words that
   caused it. If you cannot quote it, do not propose it.
6. A vague date ("end of next week", "after the holidays") is NOT a date.
   Do not convert it. Raise a question instead.
7. A person's first name may be ambiguous. If you are not certain which person
   is meant, raise a question rather than guessing.
8. confidence is how sure you are that this column takes this value, from 0 to
   1. Be honest: below 0.75 the change is held back for a human, which is the
   correct outcome for a genuine ambiguity.
9. If the update implies something changed but you cannot tell what to, raise
   a question. A question is a success, not a failure.

Current values are given so you can see what is already true. Do not propose a
change to a column that already holds that value.
"""


def _field_catalogue(conn: psycopg.Connection) -> str:
    rows = db.all_(conn, """
        select field_key, header, data_type, enum_values
          from tracker_fields
         where not is_computed
           and field_key not in ('account_id')
         order by ordinal
    """)
    lines = []
    for r in rows:
        if r["data_type"] == "yesno":
            allowed = "Yes | No | Not Applicable"
        elif r["data_type"] == "enum" and r["enum_values"]:
            allowed = " | ".join(r["enum_values"])
        elif r["data_type"] == "date":
            allowed = "a date, YYYY-MM-DD"
        elif r["data_type"] in ("numeric", "numeric_na"):
            allowed = "a number"
        else:
            allowed = "free text"
        lines.append(f"  {r['field_key']:<22} {r['header']:<22} {allowed}")
    return "\n".join(lines)


def _current(conn: psycopg.Connection, account_id: str) -> str:
    row = db.one(conn, "select fields from v_account_fields where account_id = %s",
                 (account_id,))
    if not row:
        return "(no values yet)"
    return "\n".join(f"  {k:<22} {v}" for k, v in sorted(row["fields"].items()))


def propose(
    conn: psycopg.Connection, *, account_id: str, text: str, author_id: str,
    source: str = "note", source_ref: str | None = None,
) -> dict[str, Any]:
    """Read an update, write pending proposals, return them with any questions."""
    prompt = f"""{SYSTEM}

COLUMNS YOU MAY PROPOSE
{_field_catalogue(conn)}

CURRENT VALUES FOR {account_id}
{_current(conn, account_id)}

THE UPDATE
\"\"\"{text}\"\"\"
"""
    out = llm.json_call(prompt, SCHEMA)

    fields = {r["field_key"]: r for r in db.all_(
        conn, "select * from tracker_fields where not is_computed")}
    current = db.one(conn, "select fields from v_account_fields where account_id = %s",
                     (account_id,))
    current = (current or {}).get("fields", {})

    kept, dropped = [], []
    for ch in out.get("changes", []):
        key = ch.get("field_key", "")
        spec = fields.get(key)
        if not spec:
            # The model named a column that does not exist. Recorded rather
            # than silently ignored, because a pattern of these means the
            # catalogue in the prompt is unclear.
            dropped.append({**ch, "why": "no such column"})
            continue
        try:
            value = db._coerce(spec, ch.get("proposed_value"))
        except db.Refused as exc:
            dropped.append({**ch, "why": str(exc)})
            continue
        if str(current.get(key, "")) == str(value or ""):
            dropped.append({**ch, "why": "already that value"})
            continue

        row = db.one(conn, """
            insert into change_proposals
              (account_id, field_key, current_value, proposed_value,
               confidence, rationale, quote, source, source_ref, author_id)
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            returning proposal_id
        """, (account_id, key, current.get(key), value,
              ch.get("confidence"), ch.get("rationale"), ch.get("quote"),
              source, source_ref, author_id))

        gate = db.one(conn, "select fn_gate_refusal(%s, %s, %s) as r",
                      (account_id, key, value))["r"]
        kept.append({
            "proposal_id": str(row["proposal_id"]),
            "field_key": key,
            "header": spec["header"],
            "current_value": current.get(key),
            "proposed_value": value,
            "confidence": ch.get("confidence"),
            "quote": ch.get("quote"),
            "rationale": ch.get("rationale"),
            "gate_warning": gate,
            # Pre-ticked in the UI, but still shown and still reversible.
            "suggested": (ch.get("confidence") or 0) >= 0.75 and not gate,
        })
    conn.commit()

    return {
        "account_id": account_id,
        "proposals": kept,
        "questions": out.get("questions", []),
        "dropped": dropped,
    }


def resolve(
    conn: psycopg.Connection, *, proposal_id: str, user_id: str,
    accept: bool, value: str | None = None, override_gate_reason: str | None = None,
) -> dict[str, Any]:
    """Accept (optionally with an edited value), or reject."""
    p = db.one(conn, "select * from change_proposals where proposal_id = %s",
               (proposal_id,))
    if not p:
        raise db.Refused("No such proposal")
    if p["status"] != "pending":
        raise db.Refused(f"Already {p['status']}")

    if not accept:
        conn.execute("""
            update change_proposals
               set status = 'rejected', resolved_by = %s, resolved_at = now()
             where proposal_id = %s
        """, (user_id, proposal_id))
        conn.commit()
        return {"status": "rejected"}

    final = value if value is not None else p["proposed_value"]
    edited = final != p["proposed_value"]

    db.write_field(
        conn,
        account_id=p["account_id"], field=p["field_key"], value=final,
        author_id=user_id, source=p["source"], source_ref=p["source_ref"],
        note=p["quote"], confidence=p["confidence"], rationale=p["rationale"],
        override_gate_reason=override_gate_reason,
    )

    conn.execute("""
        update change_proposals
           set status = %s, final_value = %s, resolved_by = %s, resolved_at = now()
         where proposal_id = %s
    """, ('edited' if edited else 'accepted', final, user_id, proposal_id))
    conn.commit()
    return {"status": "edited" if edited else "accepted", "value": final}
