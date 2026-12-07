"""
The chat box: ask about your own accounts.

Two things make an answer here trustworthy, and neither is a prompt
instruction.

  Scope is SQL. Both halves of the evidence - the structured rows and the
  retrieved passages - come from fn_tracker and fn_search_chunks, which
  filter on fn_authorized_accounts. An onboarding manager asking "which
  accounts are at risk?" is answered about her fourteen because the other
  forty-six were never fetched. No phrasing shakes them loose, and the answer
  says whose accounts it covered, so "nothing is at risk" and "that is not
  yours to see" do not look alike.

  Both halves, always. "How many accounts are red?" is arithmetic over typed
  columns and similarity search answers it badly. "Why is BS-TRIAL-012 stuck?"
  is in a note somebody typed and no column holds it. Routing between the two
  means getting the routing right; doing both costs one extra query and
  removes the failure mode.
"""
from __future__ import annotations

import re
from typing import Any

import psycopg

from . import db, llm

ANSWER = """\
You answer questions about onboarding accounts for a team at BiteSpeed.

You are answering {name}, {role}. Today is {clock}.

Two kinds of evidence follow. THE TRACKER is the current state of every
account this person may see - it is authoritative for anything factual:
dates, counts, statuses, who owns what. WHAT PEOPLE WROTE is prose from
notes, comments, forced gates and uploaded files, retrieved because it looks
relevant - it is where the reasons live.

THE NUMBERS are counted in SQL over exactly those accounts. They are right.

Rules:
- Answer only from the evidence below. If it is not there, say so plainly.
- Never count or total anything yourself. If a count is asked for and it is
  not in THE NUMBERS, say which accounts qualify and do not state a total.
- For anything countable or datable, use THE TRACKER, not the prose. A note
  saying "we're nearly live" does not override a WA Status column.
- When you use a passage, cite it inline as [source_ref] exactly as given.
- The tracker is already limited to what this person may see. Do not say an
  account does not exist - say you do not have it.
- Names are first names and two people share one. If who did something
  matters and the evidence does not settle it, say the name is ambiguous.
- Be short. Three sentences beats a page. Use a list only for a real list.

THE NUMBERS
{tally}

THE TRACKER ({n_rows} accounts)
{tracker}

WHAT PEOPLE WROTE
{passages}

QUESTION
{question}
"""

# The columns worth spending prompt on. The other seventy answer questions
# nobody asks a chat box.
COLS = ["account_id", "brand", "stage", "risk", "trial_status", "conversion",
        "wa_status", "internal_owner", "sales_poc", "days_in_onboarding",
        "days_to_end", "effective_end", "stuck_at", "stuck_with",
        "blocker_reason", "next_action", "priority", "go_live_readiness",
        "record_confidence", "sentiment"]


def _tally(rows: list[dict]) -> str:
    """Counts, done in Python rather than by the model.

    A language model asked to count twelve accounts will cheerfully answer
    nine, and it did. Counting is not what it is for. Every aggregate the
    chat box might be asked for is computed here, over exactly the rows the
    caller is allowed to see, and handed over as fact.
    """
    out = []
    for col in ("risk", "stage", "priority", "trial_status", "conversion",
                "go_live_readiness", "record_confidence"):
        counts: dict[str, int] = {}
        for r in rows:
            v = r.get(col)
            if v not in (None, ""):
                counts[str(v)] = counts.get(str(v), 0) + 1
        if counts:
            out.append(f"{col}: " + ", ".join(
                f"{v} = {n}" for v, n in sorted(counts.items())))
    out.append(f"total accounts you may see: {len(rows)}")
    return "\n".join(out)


def _row(r: dict) -> str:
    bits = [f"{k}={r[k]}" for k in COLS
            if k in r and r[k] not in (None, "", "Not Applicable")]
    return "- " + " | ".join(bits)


def ask(conn: psycopg.Connection, *, user_id: str, question: str,
        k: int = 8) -> dict[str, Any]:
    who = db.one(conn, "select full_name, role from users where user_id = %s",
                 (user_id,))
    rows = db.tracker(conn, user_id)

    # If the question names one account, retrieve only from that one. Asking
    # about BS-TRIAL-012 should not come back quoting a note about another
    # brand that happens to use similar words.
    m = re.search(r"\b(BS-[A-Z]+-\d+)\b", question.upper())
    only = m.group(1) if m and any(r["account_id"] == m.group(1) for r in rows) else None

    vec = llm.to_pgvector(llm.embed_one(question, task="RETRIEVAL_QUERY"))
    chunks = db.all_(conn, """
        select * from fn_search_chunks(%s, %s::vector, %s, %s, 0.30)
    """, (user_id, vec, k, only))

    passages = "\n\n".join(
        f"[{c['source_ref']}] ({c['kind']}"
        + (f", {c['author']}" if c["author"] else "")
        + f", {c['occurred_on']}, similarity {c['similarity']})\n{c['content']}"
        for c in chunks) or "(nothing relevant was found)"

    answer = llm.text_call(ANSWER.format(
        name=who["full_name"], role=who["role"].replace("_", " "),
        clock=db.clock(conn), n_rows=len(rows), tally=_tally(rows),
        tracker="\n".join(_row(r) for r in rows) or "(no accounts)",
        passages=passages, question=question))

    return {
        "question": question,
        "answer": answer,
        "chunks": [{k2: c[k2] for k2 in
                    ("account_id", "kind", "content", "source_ref",
                     "occurred_on", "author", "similarity")} for c in chunks],
        # Echoed back so the UI can show WHICH scope produced this. Without
        # it, "I don't have that" and "you may not see that" look identical.
        "scope": {"who": who["full_name"], "role": who["role"],
                  "accounts": len(rows), "account_filter": only},
    }
