"""
Turning an uploaded file into evidence and proposals. Founder only.

The upload does three things, in this order, and the order is the point:

  1. The file's bytes are hashed. The same recording uploaded twice is the
     same asset, and produces nothing the second time - no duplicate
     proposals, no second transcription bill.
  2. Its passages are chunked and embedded, so the chat box can quote them
     with a timestamp or a page number.
  3. Its text is read for changes, through exactly the same `propose` path a
     typed note takes. A file does not get a private route into the log.

Which account a file is about is the founder's call, not the model's. Asking
a model to infer it from a recording that mentions three brands is how a
blocker lands on the wrong account.
"""
from __future__ import annotations

import pathlib
from typing import Any

import psycopg

from . import db, index, ingest, propose


def ingest_file(
    conn: psycopg.Connection, *, path: pathlib.Path, account_id: str,
    uploaded_by: str, filename: str | None = None,
) -> dict[str, Any]:
    filename = filename or path.name
    sha = ingest.sha256(path)

    seen = db.one(conn, "select asset_id, filename from source_assets where sha256 = %s",
                  (sha,))
    if seen:
        return {"status": "already ingested", "filename": seen["filename"],
                "asset_id": str(seen["asset_id"]), "chunks": 0,
                "proposals": [], "dropped": [], "questions": []}

    # The people this system knows about, as spelling help for the
    # transcriber. See the comment in ingest.transcribe: a closed set to
    # choose from, not permission to assign a name.
    roster = [r["full_name"] for r in
              db.all_(conn, "select full_name from users where is_active")]

    modality, passages = ingest.load_file(path, roster)
    if not passages:
        raise ValueError(f"Nothing readable came out of {filename}")

    asset = db.one(conn, """
        insert into source_assets (sha256, filename, modality, uploaded_by)
        values (%s, %s, %s, %s) returning asset_id
    """, (sha, filename, modality, uploaded_by))
    conn.commit()

    rows = []
    for g in ingest.group(passages):
        text = ingest.render(g)
        rows.append(dict(
            account_id=account_id, kind="file", content=text,
            source_ref=g[0].where(filename), occurred_on=db.clock(conn),
            author=None, asset_id=asset["asset_id"],
            digest=index._digest("file", sha, g[0].where(filename), text)))
    n = index.store(conn, rows)

    # The whole file is read for changes, not chunk by chunk: a commitment
    # made at 03:40 and withdrawn at 31:10 has to be seen together, or the
    # first half becomes a proposal on its own.
    full = "\n".join(ingest.render(g) for g in ingest.group(passages, 10_000))
    out = propose.propose(conn, account_id=account_id, text=full,
                          author_id=uploaded_by, source="file",
                          source_ref=filename)

    return {"status": "ingested", "filename": filename, "modality": modality,
            "asset_id": str(asset["asset_id"]), "passages": len(passages),
            "chunks": n, **out}
