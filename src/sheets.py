"""
Push the tracker to Google Sheets, and read human edits back.

The sheet is the surface everyone looks at and types into; Postgres is what
remembers. Two rules keep that honest:

  - We record what we last wrote to each cell (`sheet_sync`). A cell that
    differs from that is a human edit, not an echo of our own push. Without
    this, every pull would see its own writing and treat it as news.
  - That record is also what makes the sync incremental. A push compares the
    tracker against it and sends only the cells that moved; a pull reads only
    the entered columns and compares against it in memory. The full-grid
    write is kept for the cases that need it - first push, a new account, a
    new column - and is chosen automatically, not by hand.
  - Computed columns are pushed and never read back. They are derived, so a
    value typed into one is not information - it is about to be overwritten,
    and the next push says so.
"""
from __future__ import annotations

import json
import os
from typing import Any

import psycopg
from google.oauth2 import service_account
from googleapiclient.discovery import build

from . import db
from .config import load

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
RISK_COLOURS = {
    "Red":   {"red": .99, "green": .93, "blue": .93},
    "Amber": {"red": 1.0, "green": .96, "blue": .88},
    "Green": {"red": .92, "green": .99, "blue": .94},
}


def service():
    """Authenticate to Sheets.

    GOOGLE_SA_JSON holds either a path to the service-account key file or the
    key itself. A path is the convenient thing on a laptop, where the file is
    sitting in a folder. It is useless on a host, where there is no folder to
    put it in and the only way to hand a secret to the process is an
    environment variable. Accepting both means the same variable works in
    both places and nobody has to remember which.
    """
    s = load()
    raw = (s.google_sa_json or "").strip()
    if not raw:
        raise RuntimeError(
            "GOOGLE_SA_JSON is not set, so the sheet cannot be reached. "
            "Set it to the service-account key, or to a path to it. "
            "See docs/SETUP.md part 2.")

    if raw.startswith("{"):
        try:
            info = json.loads(raw)
        except json.JSONDecodeError as exc:
            # Nearly always a half-pasted key. Say so rather than letting a
            # json error surface with no idea which variable it came from.
            raise RuntimeError(
                f"GOOGLE_SA_JSON starts like JSON but does not parse: {exc}. "
                f"Paste the whole key file, braces included."
            ) from None
        creds = service_account.Credentials.from_service_account_info(
            info, scopes=SCOPES)
    elif os.path.exists(raw):
        creds = service_account.Credentials.from_service_account_file(
            raw, scopes=SCOPES)
    else:
        raise RuntimeError(
            f"GOOGLE_SA_JSON is neither a key nor a path to one: it reads "
            f"{raw[:40]!r}, and no file is there. See docs/SETUP.md part 2.")

    return build("sheets", "v4", credentials=creds, cache_discovery=False)


def _tab_id(svc, sheet_id: str, title: str) -> int:
    """Find the tab, renaming a lone default 'Sheet1' rather than leaving it."""
    meta = svc.spreadsheets().get(spreadsheetId=sheet_id).execute()
    tabs = {s["properties"]["title"]: s["properties"]["sheetId"]
            for s in meta["sheets"]}
    if title in tabs:
        return tabs[title]

    if len(tabs) == 1 and next(iter(tabs)) in ("Sheet1", "Sheet 1"):
        only = next(iter(tabs.items()))
        svc.spreadsheets().batchUpdate(spreadsheetId=sheet_id, body={"requests": [
            {"updateSheetProperties": {
                "properties": {"sheetId": only[1], "title": title},
                "fields": "title"}}]}).execute()
        return only[1]

    r = svc.spreadsheets().batchUpdate(spreadsheetId=sheet_id, body={"requests": [
        {"addSheet": {"properties": {"title": title}}}]}).execute()
    return r["replies"][0]["addSheet"]["properties"]["sheetId"]


def _layout(conn: psycopg.Connection) -> list[dict]:
    return db.all_(conn, """
        select field_key, header, is_computed, ordinal
          from tracker_fields order by ordinal
    """)


def _a1(col: int) -> str:
    """0-based column index to a spreadsheet letter. 0 -> A, 26 -> AA."""
    s = ""
    col += 1
    while col:
        col, r = divmod(col - 1, 26)
        s = chr(65 + r) + s
    return s


def _runs(changed: list[int]) -> list[tuple[int, int]]:
    """Consecutive column indices grouped into (start, end) spans.

    Three cells next to each other are one range, not three. This is what
    keeps a push that touches a whole row down to a single range rather than
    sixty-one of them.
    """
    out: list[tuple[int, int]] = []
    for c in sorted(changed):
        if out and c == out[-1][1] + 1:
            out[-1] = (out[-1][0], c)
        else:
            out.append((c, c))
    return out


# Above this share of the grid, writing everything in one call is cheaper
# than describing the differences.
FULL_REWRITE_AT = 0.30


def push(conn: psycopg.Connection, *, format_sheet: bool = False,
         full: bool = False) -> dict[str, Any]:
    """
    Bring the sheet in line with the tracker, writing as little as possible.

    Returns what it did and why, because "nothing changed" and "rewrote
    everything" are both normal outcomes and the difference matters.
    """
    s = load()
    svc = service()
    cols = _layout(conn)
    headers = [c["header"] for c in cols]

    rows = db.all_(conn, "select * from v_account_computed order by account_id")
    account_ids = [r["account_id"] for r in rows]
    grid = {r["account_id"]: {c["field_key"]: _cell(r.get(c["field_key"]))
                              for c in cols} for r in rows}

    layout = db.one(conn, "select * from sheet_layout where sheet_tab = %s",
                    (s.sheet_tab,))
    # A cell the sheet typed and a gate or a column type refused is now a
    # pending proposal. Until somebody resolves it, the push leaves that cell
    # exactly as the person typed it. Overwriting it would be the silent
    # revert the proposal exists to avoid; re-reading it would raise the same
    # proposal again on every sync.
    open_cells = {(r["account_id"], r["field_key"]) for r in db.all_(conn, """
        select account_id, field_key from change_proposals
         where status = 'pending' and source = 'sheet'
    """)}
    pushed = {r["account_id"]: r["pushed"]
              for r in db.all_(conn, "select account_id, pushed from sheet_sync")}

    # A cell-level diff addresses the sheet by position. If a row or a column
    # has appeared, moved or gone, those positions no longer mean what they
    # meant, so the only safe move is to write the whole grid.
    reason = None
    if full:
        reason = "asked for"
    elif layout is None:
        reason = "first push"
    elif layout["accounts"] != account_ids:
        reason = "row order changed"
    elif layout["headers"] != headers:
        reason = "columns changed"

    changed: dict[int, list[int]] = {}        # row index -> column indices
    if reason is None:
        for ri, aid in enumerate(account_ids):
            was = pushed.get(aid) or {}
            now = grid[aid]
            diff = [ci for ci, c in enumerate(cols)
                    if now[c["field_key"]] != (was.get(c["field_key"]) or "")
                    and (aid, c["field_key"]) not in open_cells]
            if diff:
                changed[ri] = diff
        n_changed = sum(len(v) for v in changed.values())
        if n_changed > FULL_REWRITE_AT * len(rows) * len(cols):
            reason = f"{n_changed} cells changed"

    if reason is None and not changed:
        return {"mode": "none", "cells": 0, "api_calls": 0,
                "accounts": len(rows), "columns": len(cols)}

    if reason is not None:
        _write_full(svc, s, cols, rows, grid, account_ids)
        api_calls, written, mode = 1, len(rows) * len(cols), "full"
        touched = account_ids
    else:
        data = []
        for ri, cis in changed.items():
            for a, b in _runs(cis):
                rng = (f"'{s.sheet_tab}'!{_a1(a)}{ri + 2}:{_a1(b)}{ri + 2}")
                data.append({"range": rng, "values": [
                    [grid[account_ids[ri]][cols[ci]["field_key"]]
                     for ci in range(a, b + 1)]]})
        svc.spreadsheets().values().batchUpdate(
            spreadsheetId=s.sheet_id,
            body={"valueInputOption": "RAW", "data": data}).execute()
        api_calls, written = 1, sum(len(v) for v in changed.values())
        mode = "delta"
        touched = [account_ids[ri] for ri in changed]

    if format_sheet:
        # The only part that needs the tab's numeric id, and so the only part
        # that pays for the extra metadata round trip.
        _format(svc, s.sheet_id, _tab_id(svc, s.sheet_id, s.sheet_tab),
                cols, len(rows))
        api_calls += 2

    # Remember our own writing, so the next pull can tell a human edit from
    # an echo. One row per account, computed columns included: a computed
    # value we pushed is not news when we read it back either.
    with conn.cursor() as cur:
        cur.executemany("""
            insert into sheet_sync (account_id, pushed, pushed_at)
            values (%s, %s::jsonb, now())
            on conflict (account_id)
            do update set pushed = excluded.pushed, pushed_at = now()
        """, [(aid, json.dumps(grid[aid])) for aid in touched])
        cur.execute("""
            insert into sheet_layout (sheet_tab, accounts, headers, pushed_at)
            values (%s, %s, %s, now())
            on conflict (sheet_tab)
            do update set accounts = excluded.accounts,
                          headers = excluded.headers, pushed_at = now()
        """, (s.sheet_tab, account_ids, headers))
    conn.commit()

    return {"mode": mode, "why": reason, "cells": written,
            "rows_touched": len(touched), "api_calls": api_calls,
            "accounts": len(rows), "columns": len(cols)}


def _write_full(svc, s, cols, rows, grid, account_ids) -> None:
    header = [c["header"] for c in cols]
    body = [[grid[aid][c["field_key"]] for c in cols] for aid in account_ids]
    svc.spreadsheets().values().update(
        spreadsheetId=s.sheet_id,
        range=f"'{s.sheet_tab}'!A1",
        valueInputOption="RAW",
        body={"values": [header] + body},
    ).execute()


def _cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "Yes" if v else "No"
    s = str(v)
    # 3 rather than 3.00000 - these came out of numeric columns.
    if s.replace(".", "", 1).replace("-", "", 1).isdigit() and "." in s:
        f = float(s)
        return str(int(f)) if f.is_integer() else s
    return s


def _format(svc, sheet_id: str, tab: int, cols: list[dict], n_rows: int) -> None:
    """Freeze the header, grey the computed columns, colour the risk column."""
    risk_col = next((i for i, c in enumerate(cols) if c["field_key"] == "risk"), None)
    reqs: list[dict] = [
        {"updateSheetProperties": {
            "properties": {"sheetId": tab, "gridProperties": {"frozenRowCount": 1,
                                                              "frozenColumnCount": 2}},
            "fields": "gridProperties.frozenRowCount,gridProperties.frozenColumnCount"}},
        {"repeatCell": {
            "range": {"sheetId": tab, "startRowIndex": 0, "endRowIndex": 1},
            "cell": {"userEnteredFormat": {
                "textFormat": {"bold": True},
                "backgroundColor": {"red": .96, "green": .97, "blue": .99}}},
            "fields": "userEnteredFormat(textFormat,backgroundColor)"}},
    ]

    # Computed columns get a grey tint, because the difference between a
    # column you may type in and one that is derived is the single most
    # useful thing to see at a glance.
    first_computed = next((i for i, c in enumerate(cols) if c["is_computed"]), None)
    if first_computed is not None:
        reqs.append({"repeatCell": {
            "range": {"sheetId": tab, "startRowIndex": 1, "endRowIndex": n_rows + 1,
                      "startColumnIndex": first_computed, "endColumnIndex": len(cols)},
            "cell": {"userEnteredFormat": {
                "backgroundColor": {"red": .97, "green": .97, "blue": .97}}},
            "fields": "userEnteredFormat.backgroundColor"}})

    if risk_col is not None:
        for value, colour in RISK_COLOURS.items():
            reqs.append({"addConditionalFormatRule": {"rule": {
                "ranges": [{"sheetId": tab, "startRowIndex": 1,
                            "endRowIndex": n_rows + 1,
                            "startColumnIndex": risk_col,
                            "endColumnIndex": risk_col + 1}],
                "booleanRule": {
                    "condition": {"type": "TEXT_EQ",
                                  "values": [{"userEnteredValue": value}]},
                    "format": {"backgroundColor": colour}}},
                "index": 0}})

    svc.spreadsheets().batchUpdate(
        spreadsheetId=sheet_id, body={"requests": reqs}).execute()


def pull(conn: psycopg.Connection, *, apply: bool = True) -> dict[str, Any]:
    """
    Read the sheet and take in anything a human changed.

    Only the entered columns are read. They sit in one block at the left of
    the sheet (ordinals 1..61), and the computed block to their right is
    derived - a value typed into one is not information, it is about to be
    overwritten. Not reading it at all is both cheaper and the honest
    statement of that.

    A cell counts as edited only if it differs from what we last pushed
    there. Edits that a gate refuses are not discarded - they become
    proposals, so the person who typed it finds out why rather than watching
    it silently revert on the next push.
    """
    s = load()
    svc = service()
    cols = _layout(conn)
    entered = [c for c in cols if not c["is_computed"]]
    last = max(c["ordinal"] for c in entered) - 1          # 0-based

    got = svc.spreadsheets().values().get(
        spreadsheetId=s.sheet_id,
        range=f"'{s.sheet_tab}'!A1:{_a1(last)}",
        valueRenderOption="UNFORMATTED_VALUE").execute().get("values", [])
    if len(got) < 2:
        return {"edits": 0, "applied": 0, "queued": 0, "note": "sheet is empty",
                "cells_read": 0}

    header = got[0]
    by_header = {c["header"]: c for c in entered}
    index = {i: by_header[h] for i, h in enumerate(header) if h in by_header}
    id_col = next((i for i, h in enumerate(header) if h == "Account ID"), 0)

    pushed = {r["account_id"]: r["pushed"]
              for r in db.all_(conn, "select account_id, pushed from sheet_sync")}

    applied, queued, unknown, edits = [], [], [], 0
    for row in got[1:]:
        if id_col >= len(row):
            continue
        account_id = str(row[id_col]).strip()
        if not account_id:
            continue
        was = pushed.get(account_id)
        if was is None:
            # A row typed straight into the sheet. Creating an account needs
            # an owner and an id scheme, so this is surfaced rather than
            # guessed at.
            unknown.append(account_id)
            continue

        for i, spec in index.items():
            value = _cell(row[i]) if i < len(row) else ""
            if value == (was.get(spec["field_key"]) or ""):
                continue
            edits += 1
            if not apply:
                queued.append({"account_id": account_id,
                               "field": spec["field_key"], "value": value})
                continue
            try:
                db.write_field(
                    conn, account_id=account_id, field=spec["field_key"],
                    value=value or None, author_id=None, source="sheet",
                    system=True, source_ref=s.sheet_id,
                    note="Edited in the sheet")
                applied.append((account_id, spec["field_key"], value))
            except db.Refused as exc:
                db.one(conn, """
                    insert into change_proposals
                      (account_id, field_key, current_value, proposed_value,
                       confidence, rationale, quote, source, source_ref)
                    values (%s, %s, %s, %s, 1.0, %s, 'Typed into the sheet',
                            'sheet', %s)
                    returning proposal_id
                """, (account_id, spec["field_key"],
                      was.get(spec["field_key"]), value, str(exc), s.sheet_id))
                # Record what the sheet now holds for that cell, so the next
                # pull sees no difference and does not raise the proposal a
                # second time. The value is not accepted - it is acknowledged.
                conn.execute("""
                    update sheet_sync
                       set pushed = pushed || jsonb_build_object(%s::text, %s::text)
                     where account_id = %s
                """, (spec["field_key"], value, account_id))
                queued.append({"account_id": account_id,
                               "field": spec["field_key"], "value": value,
                               "refused": str(exc)})
    conn.commit()

    return {"edits": edits, "applied": len(applied), "queued": len(queued),
            "unknown_rows": unknown, "details": queued[:10],
            "cells_read": sum(len(r) for r in got[1:])}
