# Where this system deliberately differs from the workbook

Every computed column is translated from the sheet's own formula, and
`scripts/verify_computed.py` diffs all 60 accounts against the values Excel
cached — 1,320 assertions. Anything in this file is an **expected** mismatch.
Anything not in this file is a bug in the translation.

---

## 1. `Not Applicable` is no longer greater than zero

**The workbook:** `Journeys Live` and `Broadcasts` hold either a count or the
string `Not Applicable`. Several formulas test `> 0`:

```
BQ Go-Live Readiness   =IF(OR(AK5>0,X5>0),"Live", ...
BM Record Confidence   =IF(AND(OR(AK5>0,AE5>0), Y5<>"Yes", ...
```

In Excel, **text compares greater than any number**. So `"Not Applicable" > 0`
evaluates TRUE, and an account with marketing switched off is scored as
**Live** on the strength of a journey count that does not exist. The same
comparison can push `Record Confidence` to `Stale`.

**Here:** `Not Applicable` becomes null, so the comparison is false. The
string is still available as `journeys_live_raw` / `broadcasts_raw` for the
gates, which legitimately need to know a step is switched off.

**Why this is the right call:** `Not Applicable` means the customer bought a
plan that does not include the feature. Reading that as evidence of being live
inverts the meaning of the column.

**If you disagree,** it is a one-line change in `sql/020_computed.sql` — the
`coalesce(journeys_live, 0) > 0` tests — and the deviation disappears.

---

## 2. Blank cells, kept faithful

These are Excel coercions that *are* reproduced, because they match intent:

| Formula | Blank behaviour | Kept because |
|---|---|---|
| `F3` `review_due < clock` | a missing review date counts as overdue | a review nobody booked **is** overdue |
| `BL` `effective_end < clock` | a missing end date counts as expired | an open-ended trial is a data gap worth surfacing |
| `revenue = 0`, `open_questions >= 5` | blank reads as 0 | same as the sheet |
| `review_done <> "Yes"` | blank reads as not-yes | same as the sheet |

In SQL every one of these needs an explicit `coalesce` or the comparison
returns null and the branch silently never fires. They are written out
individually in `020_computed.sql` rather than relying on a default.

---

## 3. Two people named Rohan

The tracker stores first names only, and `Rohan` is both an onboarding manager
(12 accounts) and a sales POC (14 accounts). Resolution is therefore on
`(name, role)`, and a bare `Rohan` arriving in free text resolves to **null**
rather than to the more frequent of the two. The raw string is always kept
beside the resolved id.

---

## 4. `External platform` capitalisation

`step_owners` uses `External platform` (from the Playbook sheet);
the `Blocker Owner` column uses `External Platform`. Both are preserved as
written. Comparisons that span the two are case-insensitive.

---

## 5. What the workbook detects, this prevents

Not a deviation in output — a deviation in **when**. The sheet records a
dependency violation after it is typed and marks the record `Stale`; there are
63 such violations in the source file. Here the gate refuses the entry at the
form, with an override that costs a written reason. Over time the two systems
therefore disagree about history on purpose: this one has fewer stale records
because fewer were ever created.
