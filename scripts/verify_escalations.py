"""
End-to-end check of the escalation ladder and the dashboard, against the
running app rather than against the database.

Everything here goes through HTTP with a real token, because the point is to
prove that scoping, refusals and the lifecycle hold at the door people
actually use. A test that calls the SQL directly would pass even if the API
forgot to pass a user id.

Run the server first:  python -m uvicorn app.main:app --port 8010
Then:                  python scripts/verify_escalations.py
"""
from __future__ import annotations

import os
import pathlib
import sys

import httpx

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from src.config import ROOT  # noqa: E402  (loads .env)

BASE = os.environ.get("OS_BASE", "http://127.0.0.1:8010")
PW = os.environ["DEMO_PASSWORD"]

ok = fail = 0


def check(label: str, got, want=True, note: str = "") -> None:
    global ok, fail
    passed = (got == want) if not callable(want) else want(got)
    print(f"  {'PASS' if passed else 'FAIL'}  {label}"
          + (f"   [{got}]" if not passed or note == "show" else "")
          + (f"   {note}" if note and note != "show" else ""))
    if passed:
        ok += 1
    else:
        fail += 1


def login(email: str) -> httpx.Client:
    c = httpx.Client(base_url=BASE, timeout=60)
    r = c.post("/api/login", json={"email": email, "password": PW})
    r.raise_for_status()
    c.headers["Authorization"] = f"Bearer {r.json()['access_token']}"
    return c


print("\n=== sign in ===")
founder = login("founder@bitespeed.demo")
nidhi = login("om.nidhi@bitespeed.demo")
anika = login("sales.anika@bitespeed.demo")
for name, c in [("founder", founder), ("nidhi", nidhi), ("anika", anika)]:
    me = c.get("/api/me").json()
    print(f"  {name:8} {me['role']:<18} {me['accounts']} accounts, clock {me['clock']}")

print("\n=== the queue exists and is scoped ===")
f_esc = founder.get("/api/escalations").json()
n_esc = nidhi.get("/api/escalations").json()
a_esc = anika.get("/api/escalations").json()
check("founder sees the whole queue", f_esc["tally"]["open"] > 0, note="show")
check("a manager sees strictly fewer", n_esc["tally"]["open"] < f_esc["tally"]["open"],
      note=f"{n_esc['tally']['open']} vs {f_esc['tally']['open']}")
check("sales sees strictly fewer", a_esc["tally"]["open"] < f_esc["tally"]["open"],
      note=f"{a_esc['tally']['open']} vs {f_esc['tally']['open']}")

f_accts = {r["account_id"] for r in f_esc["rows"]}
n_accts = {r["account_id"] for r in n_esc["rows"]}
check("a manager's queue is a subset of the founder's", n_accts <= f_accts)
check("every row carries a named assignee",
      all(r["assignee"] for r in f_esc["rows"]))
check("every row carries a rung", all(r["rung"] for r in f_esc["rows"]))
check("rows come back in rung order",
      [r["rung"] for r in f_esc["rows"]] == sorted(r["rung"] for r in f_esc["rows"]))

print("\n=== the queue matches the flags it is derived from ===")
tracker = founder.get("/api/tracker").json()["rows"]
FLAGS = ["f1_expired", "f2_stale", "f3_review_overdue", "f4_no_value_d7",
         "f5_escalation", "f6_no_fwd_date", "f7_value_unclaimed",
         "f8_unowned_blocker", "f9_date_error", "f10_open_questions"]
for fl in FLAGS:
    from_tracker = sum(1 for r in tracker if (r.get(fl) or "") != "")
    from_queue = sum(1 for r in f_esc["rows"] if r["trigger_key"] == fl)
    check(f"{fl:<20} queue matches tracker", from_queue, from_tracker,
          note=f"{from_queue}")

print("\n=== mine filter ===")
mine = nidhi.get("/api/escalations?mine=true").json()
check("mine is a subset of the manager's queue",
      len(mine["rows"]) <= len(n_esc["rows"]),
      note=f"{len(mine['rows'])} of {len(n_esc['rows'])}")
check("everything in mine is actually assigned to me",
      all(r["assignee"] == "Nidhi" for r in mine["rows"]))

print("\n=== acknowledge ===")
# Pick one that is NOT already acknowledged, so the script can be re-run
# against a database it has already touched. Acknowledging is idempotent in
# the app; it is the assertion about the count that needs a fresh row.
target = next((x for x in n_esc["rows"] if not x["acknowledged_at"]), n_esc["rows"][0])
was_unack = n_esc["tally"]["unacknowledged"]
r = nidhi.post(f"/api/escalation/{target['escalation_id']}/ack",
               json={"note": "Picked this up, chasing the customer today."})
check("a manager can acknowledge their own", r.status_code, 200)
after = nidhi.get("/api/escalations").json()
got = next(x for x in after["rows"] if x["escalation_id"] == target["escalation_id"])
check("it comes back acknowledged", bool(got["acknowledged_at"]))
check("by the right person", got["acknowledged_by_name"], "Nidhi")
check("the unacknowledged count fell by one",
      after["tally"]["unacknowledged"], max(was_unack - 1, 0))
# Acknowledging twice must not move the count again, or a double click would
# look like progress.
nidhi.post(f"/api/escalation/{target['escalation_id']}/ack", json={})
again = nidhi.get("/api/escalations").json()
check("acknowledging twice changes nothing",
      again["tally"]["unacknowledged"], after["tally"]["unacknowledged"])
check("and does not steal it from the first person",
      next(x for x in again["rows"]
           if x["escalation_id"] == target["escalation_id"])["acknowledged_by_name"],
      "Nidhi")
acct = founder.get(f"/api/account/{target['account_id']}").json()
check("the note is on the account as a comment",
      any("Picked this up" in c["body"] for c in acct["comments"]))

print("\n=== acknowledge is refused across the scope boundary ===")
outside = next((x for x in f_esc["rows"] if x["account_id"] not in n_accts), None)
r = nidhi.post(f"/api/escalation/{outside['escalation_id']}/ack", json={})
check("a manager cannot acknowledge somebody else's", r.status_code, 404)
check("and is told nothing about it", "not yours" in r.json()["detail"])

print("\n=== a flag-backed escalation has no close button ===")
r = nidhi.post(f"/api/escalation/{target['escalation_id']}/resolve",
               json={"reason": "it is fine honestly"})
check("resolve is refused on an automatic rung", r.status_code, 422)
check("and says why", "clears itself" in r.json()["detail"])

print("\n=== raising one by hand ===")
acct_id = n_esc["rows"][0]["account_id"]
r = nidhi.post("/api/escalation/raise", json={
    "account_id": acct_id, "trigger_key": "customer_concern",
    "note": "Asked for a timeline on today's call and was unhappy."})
check("a concern can be raised", r.status_code, 200)
raised = r.json()["escalation_id"]
r2 = nidhi.post("/api/escalation/raise", json={
    "account_id": acct_id, "trigger_key": "customer_concern"})
check("the same one cannot be raised twice", r2.status_code, 409)
r3 = nidhi.post("/api/escalation/raise", json={
    "account_id": acct_id, "trigger_key": "f2_stale"})
check("an automatic trigger cannot be raised by hand", r3.status_code, 422)

print("\n=== a hand-raised one survives the sync, then resolves ===")
q = nidhi.get("/api/escalations").json()          # this calls fn_sync
check("still open after a sync",
      any(x["escalation_id"] == raised for x in q["rows"]))
row = next(x for x in q["rows"] if x["escalation_id"] == raised)
check("it is marked manual", row["manual"], True)
check("it carries the note", "unhappy" in (row["note"] or ""))
r = nidhi.post(f"/api/escalation/{raised}/resolve", json={"reason": ""})
check("resolving with no reason is refused", r.status_code, 422)
r = nidhi.post(f"/api/escalation/{raised}/resolve",
               json={"reason": "Called back with a dated plan."})
check("resolving with a reason works", r.status_code, 200)
q2 = nidhi.get("/api/escalations").json()
check("it leaves the queue",
      not any(x["escalation_id"] == raised for x in q2["rows"]))

print("\n=== the on-call rota ===")
people = founder.get("/api/people").json()["rows"]
akanksha = next(p for p in people if p["full_name"] == "Akanksha")
clock = founder.get("/api/me").json()["clock"]
r = anika.post("/api/oncall", json={"user_id": akanksha["user_id"],
                                    "starts_on": clock, "ends_on": clock})
check("only the founder may set the rota", r.status_code, 403)
r = founder.post("/api/oncall", json={"user_id": akanksha["user_id"],
                                      "starts_on": clock, "ends_on": clock})
check("the founder may", r.status_code, 200)
q3 = founder.get("/api/escalations").json()
check("the on-call is now named", q3["on_call"], "Akanksha")
oncall_rows = [x for x in q3["rows"] if x["trigger_key"] == "f5_escalation"]
check("escalation rungs now route to her, not to the fallback",
      all(x["assignee"] == "Akanksha" for x in oncall_rows) if oncall_rows else True,
      note=f"{len(oncall_rows)} rows")
r = founder.post("/api/oncall", json={"user_id": akanksha["user_id"],
                                      "starts_on": clock, "ends_on": "2020-01-01"})
check("a rota that ends before it starts is refused", r.status_code, 422)

print("\n=== the dashboard ===")
d = founder.get("/api/dashboard").json()
dn = nidhi.get("/api/dashboard").json()
by = {k["kpi_key"]: k for k in d["kpis"]}
byn = {k["kpi_key"]: k for k in dn["kpis"]}
check("both panels are present",
      {k["panel"] for k in d["kpis"]}, {"record", "used"})
check("every KPI has a target", all(k["target"] for k in d["kpis"]))
check("stale records matches the tracker",
      by["f2_stale"]["n"], sum(1 for r in tracker if r["f2_stale"]))
check("expired matches the tracker",
      by["f1_expired"]["n"], sum(1 for r in tracker if r["f1_expired"]))
check("on plan matches the tracker",
      by["on_plan"]["n"], sum(1 for r in tracker if r["priority"] == "11 On plan"))
check("a manager's numbers are smaller than the founder's",
      byn["f2_stale"]["n"] < by["f2_stale"]["n"],
      note=f"{byn['f2_stale']['n']} vs {by['f2_stale']['n']}")
check("value at risk is carried alongside the count",
      float(by["f2_stale"]["value_at_risk"]) > 0,
      note=f"Rs {float(by['f2_stale']['value_at_risk'])/1e5:.2f}L")
check("exposure is ordered by unconverted value, largest first",
      [float(e["unconverted"]) for e in d["exposure"]]
      == sorted((float(e["unconverted"]) for e in d["exposure"]), reverse=True))
check("the snapshot series exists", len(d["trend"]) > 0, note=f"{len(d['trend'])} points")
check("a second load does not duplicate the day's snapshot",
      len(founder.get("/api/dashboard").json()["trend"]), len(d["trend"]))

print("\n=== nothing is reachable without a token ===")
anon = httpx.Client(base_url=BASE, timeout=30)
for path in ["/api/escalations", "/api/dashboard"]:
    check(f"{path} refuses an anonymous caller",
          anon.get(path).status_code, 401)

print(f"\n{'=' * 52}\n  {ok} passed, {fail} failed\n{'=' * 52}")
sys.exit(1 if fail else 0)
