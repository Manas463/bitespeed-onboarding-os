# What scales, what doesn't, and the numbers behind both

Everything below was measured against the live Supabase project on
2026-12-06, not estimated. The load tests ran inside a transaction that was
rolled back, so nothing synthetic is in the database.

## 1. The sheet sync no longer compares the grid

It used to. Every push wrote all 60 x 83 = 4,980 cells and re-upserted 3,660
rows into `sheet_sync` — one per cell — whether or not anything had moved.
Every pull read the whole grid back and read those 3,660 rows out again.

What replaced it:

- `sheet_sync` is **one row per account** holding a jsonb object of every
  column we last wrote. 60 rows instead of 4,980.
- A push reads the tracker, compares it to that record in memory, and sends
  only the cells that differ — grouped into contiguous ranges, so a row with
  three adjacent changes is one range, not three.
- A pull reads **only the entered columns** (A..BI). The computed block to
  their right is derived; a value typed into it is about to be overwritten,
  so not reading it is both cheaper and the honest statement of that.
- `sheet_layout` remembers the row order and the header row. The sheet is
  addressed by position, so if a row or column appears, moves or disappears
  a cell-level diff would write to the wrong place. The push notices and
  rewrites the whole grid instead. The same happens above 30% changed, where
  one big write is cheaper than describing the differences.

Measured, end to end through `POST /api/sync`:

| | before | now |
|---|---|---|
| push, nothing changed | 4,980 cells written, 3,660 upserts, 3.7 s | **0 cells, 0 API calls**, 2.0 s |
| push, one field changed | 4,980 cells written | **1 cell**, 1 API call |
| pull | 4,980 cells read | **3,451 cells read** (entered block only) |
| `sheet_sync` rows | 3,660 | 60 |

The ~2 s floor on each half is one HTTPS round trip to Google. That does not
go away and does not grow: it is the same one call whether one cell changed
or a thousand.

## 2. The read path, measured at 1x, 10x and 41x

Clones of the real 60 accounts, inserted and rolled back:

| | 60 accounts<br>3.2k log rows | 600 accounts<br>32k log rows | 2,460 accounts<br>132k log rows |
|---|---|---|---|
| `v_account_fields` (the fold) | 373 ms | 1,138 ms | 2,033 ms |
| `v_account_computed` (83 cols) | 203 ms | 581 ms | 1,201 ms |
| `v_attention` | 152 ms | 466 ms | 813 ms |
| `fn_tracker` (one OM, 14 rows) | 207 ms | 309 ms | 812 ms |

41x the data costs about 6x the time. The append-only log is not the problem:
`idx_log_account (account_id, field_key, seq desc)` means the fold is an index
probe per account per field, so adding *history* to an account is nearly free —
it is adding *accounts* that costs.

## 3. The one thing that is wrong in that table

`fn_tracker` is a single onboarding manager's 14 rows, and it goes from 207 ms
to 812 ms as other people's accounts arrive. It should not care. It computes
all 83 columns for every account and then filters to the ones she may see.

The fix is to push the authorisation filter underneath the computed CTEs in
`sql/020_computed.sql` so only her accounts are ever folded. It is a real
refactor of that file rather than a one-line change, which is why it is
written down here instead of done. Below a few hundred accounts it does not
matter; it is the first thing to do above that.

## 4. What breaks first, in order

1. **Google's write quota**, not ours: 60 write requests per minute per user.
   A sync is one write. Fine for a team pressing a button; not fine for a
   per-keystroke live sync, which is why there isn't one.
2. **`v_account_fields` past a few thousand accounts.** The fold is recomputed
   on every read. The answer is a materialised view refreshed on write, or a
   `current_value` table maintained by a trigger on `account_field_log` — both
   keep the log as the source of truth and make reads O(accounts).
3. **One sheet, 10M cells.** 83 columns gives about 120,000 accounts. Not the
   binding constraint.
4. **The sheet as an access-control surface.** Google shares it as one object,
   so anyone who can edit it can change any account. Role scoping holds inside
   the app and not in the sheet. This is a property of the design, not a limit
   to be raised.

## 5. What a sheet edit costs now

A person types into the sheet. The next sync:

- reads 3,451 cells in one call, finds the one that differs from what we wrote;
- if it is legal, appends one row to the log — `source='sheet'`, the previous
  value still there at the earlier seq;
- if a gate or the column type refuses it, raises **one** proposal and records
  the typed value as acknowledged, so the same edit is not raised again on
  every subsequent sync. The cell is left as the person typed it, and the push
  skips that cell until somebody resolves the proposal. Accept it and the
  accepted value is written back; reject it and the next push restores the
  real one.
