"""
What the chat box can search.

The tracker's 83 columns answer *what* is true. They do not answer *why*, and
the why is already in the database as prose nobody can read without opening
one account at a time:

  note      - what somebody typed at the end of a day, verbatim
  comment   - the reason beside a flag or a forced gate
  decision  - a gate override and the reason it cost
  change    - a restatement of one accepted field change, with its quote

That last kind is the one that earns its keep. A raw note says "WhatsApp is
live as of today"; the change chunk says "BS-TRIAL-008 WA Status went Not
Applicable -> Live on 2026-05-31, from Nidhi's note, quoting 'WhatsApp is live
as of today.'" The second retrieves far better, because the answer is already
a sentence rather than a conversation.

Every chunk carries `digest`, a hash of what it is a chunk of. Re-indexing is
therefore free and idempotent: nothing is embedded twice, and the embedding
cache means even a rebuilt database costs nothing the second time.
"""
from __future__ import annotations

import hashlib
from typing import Any

import psycopg

from . import db, llm


def _digest(*parts: Any) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:32]


# ---------------------------------------------------------------- the corpus
def _pending(conn: psycopg.Connection) -> list[dict]:
    """Everything that should be searchable and is not yet."""
    rows: list[dict] = []

    for n in db.all_(conn, """
        select n.note_id, n.account_id, n.body, n.occurred_on, n.kind,
               u.full_name as author
          from notes n join users u on u.user_id = n.author_id
    """):
        rows.append(dict(
            account_id=n["account_id"], kind="note", content=n["body"],
            source_ref=f"note {str(n['note_id'])[:8]}", occurred_on=n["occurred_on"],
            author=n["author"], note_id=n["note_id"],
            digest=_digest("note", n["note_id"], n["body"])))

    for c in db.all_(conn, """
        select c.comment_id, c.account_id, c.body, c.subject_type, c.subject_ref,
               c.created_at::date as on_, u.full_name as author
          from comments c join users u on u.user_id = c.author_id
    """):
        rows.append(dict(
            account_id=c["account_id"], kind="comment",
            content=f"Comment on {c['subject_type']}"
                    f"{' ' + c['subject_ref'] if c['subject_ref'] else ''}: {c['body']}",
            source_ref=f"comment {str(c['comment_id'])[:8]}", occurred_on=c["on_"],
            author=c["author"], digest=_digest("comment", c["comment_id"], c["body"])))

    for o in db.all_(conn, """
        select o.override_id, o.account_id, o.gate, o.reason, f.header,
               o.created_at::date as on_, u.full_name as author
          from gate_overrides o
          join users u on u.user_id = o.author_id
          join tracker_fields f on f.field_key = o.field_key
    """):
        rows.append(dict(
            account_id=o["account_id"], kind="decision",
            content=(f"{o['author']} forced the '{o['gate']}' gate to set "
                     f"{o['header']} on {o['account_id']}, giving the reason: "
                     f"{o['reason']}"),
            source_ref=f"gate override {str(o['override_id'])[:8]}",
            occurred_on=o["on_"], author=o["author"],
            digest=_digest("override", o["override_id"])))

    # One sentence per accepted change. The previous value comes from the log
    # itself, which is the whole reason the log is append-only.
    for l in db.all_(conn, """
        select l.log_id, l.account_id, l.value, l.observed_on, l.rationale,
               l.note, l.source, f.header, u.full_name as author,
               lag(l.value) over (partition by l.account_id, l.field_key
                                  order by l.seq) as was
          from account_field_log l
          join tracker_fields f on f.field_key = l.field_key
          left join users u on u.user_id = l.author_id
         where l.source <> 'import'
    """):
        moved = (f"went {l['was'] or 'blank'} -> {l['value'] or 'blank'}"
                 if l["was"] != l["value"] else f"was confirmed as {l['value']}")
        why = l["rationale"] or l["note"] or ""
        rows.append(dict(
            account_id=l["account_id"], kind="change",
            content=(f"{l['account_id']} {l['header']} {moved} on "
                     f"{l['observed_on']}, from {l['author'] or 'the ' + l['source']}"
                     + (f". {why}" if why else "")),
            source_ref=f"change {str(l['log_id'])[:8]}", occurred_on=l["observed_on"],
            author=l["author"], digest=_digest("change", l["log_id"])))

    return rows


def store(conn: psycopg.Connection, rows: list[dict]) -> int:
    """Embed and store anything whose digest is not already in the table."""
    if not rows:
        return 0
    have = {r["digest"] for r in db.all_(conn,
            "select digest from chunks where digest is not null")}
    fresh = [r for r in rows if r["digest"] not in have]
    # Two chunks of the same text in one batch would collide on the unique
    # index, so drop duplicates before embedding rather than after paying.
    seen: set[str] = set()
    fresh = [r for r in fresh if not (r["digest"] in seen or seen.add(r["digest"]))]
    if not fresh:
        return 0

    vectors = llm.embed([r["content"] for r in fresh], task="RETRIEVAL_DOCUMENT")
    with conn.cursor() as cur:
        cur.executemany("""
            insert into chunks (account_id, note_id, asset_id, kind, content,
                                source_ref, occurred_on, author, digest, embedding)
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector)
            on conflict (digest) where digest is not null do nothing
        """, [(r["account_id"], r.get("note_id"), r.get("asset_id"), r["kind"],
               r["content"], r["source_ref"], r["occurred_on"], r["author"],
               r["digest"], llm.to_pgvector(v))
              for r, v in zip(fresh, vectors)])
    conn.commit()
    return len(fresh)


def reindex(conn: psycopg.Connection) -> dict[str, int]:
    """Bring the index up to date. Safe to run as often as you like."""
    rows = _pending(conn)
    added = store(conn, rows)
    by_kind = db.all_(conn, "select kind, count(*) n from chunks group by kind order by kind")
    return {"added": added, "total": sum(r["n"] for r in by_kind),
            **{r["kind"]: r["n"] for r in by_kind}}
