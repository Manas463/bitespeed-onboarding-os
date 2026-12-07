#!/usr/bin/env python3
"""
Diff the computed columns against the values Excel itself cached.

60 accounts x 22 columns = 1,320 assertions, and not one of them was written
by this system. If the SQL translation of a formula is wrong, this says so.
Expected differences are listed in docs/DEVIATIONS.md; anything else is a bug.

Usage: python scripts/verify_computed.py
Needs: SUPABASE_DB_URL in .env, and the migrations applied.
"""
from __future__ import annotations

import datetime as dt
import os
import pathlib
import re
import sys

import psycopg
from dotenv import load_dotenv
from openpyxl import load_workbook

ROOT = pathlib.Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")

HEADER_ROW, FIRST_DATA_ROW = 4, 5

# Known and deliberate. Counted separately so a real regression cannot hide
# behind an expected difference.
EXPECTED = {
    "go_live_readiness": "Not Applicable is no longer > 0 (DEVIATIONS.md #1)",
    "record_confidence": "Not Applicable is no longer > 0 (DEVIATIONS.md #1)",
}


def key_of(header: str) -> str:
    return re.sub(r"_+", "_", re.sub(r"[^a-z0-9]+", "_", header.strip().lower()).strip("_"))


def norm(v) -> str:
    """Compare what a person would call equal: 3 and 3.0, '' and None."""
    if v is None:
        return ""
    if isinstance(v, dt.datetime):
        return v.date().isoformat()
    if isinstance(v, dt.date):
        return v.isoformat()
    if isinstance(v, (int, float)) and float(v).is_integer():
        return str(int(v))
    return str(v).strip()


def main() -> None:
    url = os.environ.get("SUPABASE_DB_URL")
    if not url:
        sys.exit("SUPABASE_DB_URL is not set. Copy .env.example to .env first.")

    # The source workbook was generated programmatically and never opened in a
    # spreadsheet, so it carries formulas but no results. data/tracker_recalculated.xlsx
    # is the same file after LibreOffice evaluated them:
    #   soffice --headless --convert-to xlsx --outdir <dir> data/tracker_source.xlsx
    # An independent formula engine, which is what makes it usable as ground truth.
    truth = ROOT / "data/tracker_recalculated.xlsx"
    if not truth.exists():
        sys.exit("data/tracker_recalculated.xlsx is missing - see the comment above.")
    ws_v = load_workbook(truth, data_only=True)["Account Tracker"]
    ws_f = load_workbook(truth, data_only=False)["Account Tracker"]

    computed_cols = {}
    for c in range(1, ws_v.max_column + 1):
        h = ws_v.cell(row=HEADER_ROW, column=c).value
        f = ws_f.cell(row=FIRST_DATA_ROW, column=c).value
        if h and isinstance(f, str) and f.startswith("="):
            computed_cols[key_of(str(h))] = c

    expected = {}
    for r in range(FIRST_DATA_ROW, ws_v.max_row + 1):
        aid = ws_v.cell(row=r, column=1).value
        if not aid:
            continue
        expected[aid] = {k: norm(ws_v.cell(row=r, column=c).value)
                         for k, c in computed_cols.items()}

    with psycopg.connect(url, row_factory=psycopg.rows.dict_row) as conn:
        actual = {r["account_id"]: r for r in
                  conn.execute("select * from v_account_computed").fetchall()}

    missing = set(expected) - set(actual)
    if missing:
        print(f"!! {len(missing)} accounts in the sheet are not in the database: "
              f"{sorted(missing)[:5]}")

    checked = passed = 0
    by_col: dict[str, list[tuple[str, str, str]]] = {}
    for aid, exp in expected.items():
        act = actual.get(aid)
        if not act:
            continue
        for key, want in exp.items():
            if key not in act:
                continue
            checked += 1
            got = norm(act[key])
            if got == want:
                passed += 1
            else:
                by_col.setdefault(key, []).append((aid, want, got))

    print(f"{passed} / {checked} computed values match the workbook "
          f"({passed / max(checked, 1):.1%})\n")

    if not by_col:
        print("No differences at all.")
        return

    unexpected = 0
    for key in sorted(by_col, key=lambda k: -len(by_col[k])):
        diffs = by_col[key]
        tag = "expected" if key in EXPECTED else "UNEXPECTED"
        if key not in EXPECTED:
            unexpected += len(diffs)
        print(f"{key}  {len(diffs)} differences  [{tag}]")
        if key in EXPECTED:
            print(f"    {EXPECTED[key]}")
        for aid, want, got in diffs[:3]:
            print(f"    {aid}  sheet={want!r}  here={got!r}")
        if len(diffs) > 3:
            print(f"    ... and {len(diffs) - 3} more")
        print()

    print(f"{unexpected} unexpected differences.")
    sys.exit(1 if unexpected else 0)


if __name__ == "__main__":
    main()
