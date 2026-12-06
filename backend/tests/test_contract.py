"""Contract test: the backend must return what the frontend's mock mode returns.

It runs the frontend's own mock API (frontend/js/api.js) in Node, then calls the
same endpoints on the backend and compares every field (numbers to 0.001).
Needs: Node.js on PATH, and the database filled by `python -m backend.load_db`.
Patient-level endpoints need a session, so a throwaway administrator signs in (and is removed).
Values that depend on live operational data (today's date, permissions, follow-up activity
logged in the app) are compared by shape only.
Run from the project folder:   python -m pytest backend/tests -q
"""
import json
import shutil
import subprocess
from pathlib import Path

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.accounts import create_account
from backend.db import engine
from backend.main import app

HERE = Path(__file__).resolve().parent
FRONT = HERE.parents[1] / "frontend"
client = TestClient(app)
_ADMIN = f"ct_{uuid.uuid4().hex[:8]}"
_HDR = {}
_ANALYST = _ADMIN + "_qa"
_AHDR = {}     # analytics are analyst-only


@pytest.fixture(scope="module", autouse=True)
def admin_session():
    create_account(username=_ADMIN, full_name="Contract test", role="Administrator", password="Contract1Pass",
                   status="active", is_verified=True)
    create_account(username=_ANALYST, full_name="Contract analyst", role="Quality Improvement Analyst",
                   password="Contract1Pass", status="active", is_verified=True)
    _HDR["Authorization"] = "Bearer " + client.post(
        "/api/auth/login", json={"username": _ADMIN, "password": "Contract1Pass"}).json()["token"]
    _AHDR["Authorization"] = "Bearer " + client.post(
        "/api/auth/login", json={"username": _ANALYST, "password": "Contract1Pass"}).json()["token"]
    yield
    with engine.begin() as c:
        for u in (_ADMIN, _ANALYST):
            c.execute(text("DELETE FROM sessions WHERE account_id IN (SELECT account_id FROM staff_accounts WHERE username = :u)"), {"u": u})
            c.execute(text("DELETE FROM staff_accounts WHERE username = :u"), {"u": u})
            c.execute(text("DELETE FROM audit_log WHERE actor_username = :u"), {"u": u})


@pytest.fixture(scope="module")
def mock(tmp_path_factory):
    if not shutil.which("node"):
        pytest.skip("Node.js not installed")
    out = tmp_path_factory.mktemp("m") / "mock_out.json"
    subprocess.run(["node", str(HERE / "mock_dump.mjs"), str(FRONT.resolve()), str(out)],
                   check=True, capture_output=True)
    return json.loads(out.read_text())


IGNORE = {"week_start",  # mock mode shifts week labels by a day in UTC+ timezones; the API is correct
          "today", "permissions", "operations", "as_of",    # live/viewer-dependent values
          "read_only"}   # guest vs staff worklist: depends on who is signed in


def same(a, b, path="$"):
    if isinstance(a, dict):
        assert isinstance(b, dict), f"{path}: expected object"
        assert set(a) == set(b), f"{path}: keys differ. mock-only {set(a) - set(b)}, api-only {set(b) - set(a)}"
        for k in a:
            if k not in IGNORE:
                same(a[k], b[k], f"{path}.{k}")
    elif isinstance(a, list):
        assert isinstance(b, list) and len(a) == len(b), f"{path}: list length {len(a)} vs {len(b) if isinstance(b, list) else b}"
        for i, (x, y) in enumerate(zip(a, b)):
            same(x, y, f"{path}[{i}]")
    elif isinstance(a, (int, float)) and not isinstance(a, bool) and isinstance(b, (int, float)) and not isinstance(b, bool):
        assert abs(a - b) <= 1e-3 + 1e-6 * abs(a), f"{path}: {a} vs {b}"
    else:
        assert a == b, f"{path}: {a!r} vs {b!r}"


def get(url):
    analytics = url.startswith(("/api/overview", "/api/analytics/", "/api/cohorts"))
    r = client.get(url, headers=_AHDR if analytics else _HDR)
    assert r.status_code == 200, f"{url}: {r.status_code} {r.text}"
    return r.json()


def only_mock_followups(live, mock_ids):
    """Follow-ups created in the running app (not in the mock data) are operational data the
    mock can't know about; show those rows as 'Not started' so the rest is compared exactly."""
    live = json.loads(json.dumps(live))
    for r in live["rows"]:
        if r["followup_id"] and r["followup_id"] not in mock_ids:
            r["followup_id"], r["followup_status"] = None, "Not started"
    cap = live["capacity"]
    every = live["rows"] if not live.get("_filtered") else live["rows"]
    live["summary"]["assigned_within_capacity"] = sum(r["rank"] <= cap and bool(r["followup_id"]) for r in every)
    return live


def test_worklist(mock):
    m = mock["meta"]
    ids = {f["id"] for f in mock["followups"]}
    same(mock["worklist"], only_mock_followups(get(f"/api/worklist?date={m['date']}&capacity=30"), ids))
    filt = get(f"/api/worklist?date={m['pastDate']}&capacity=20&tier=High")
    full = only_mock_followups(get(f"/api/worklist?date={m['pastDate']}&capacity=20"), ids)
    filt["summary"]["assigned_within_capacity"] = full["summary"]["assigned_within_capacity"]
    for r in filt["rows"]:
        if r["followup_id"] and r["followup_id"] not in ids:
            r["followup_id"], r["followup_status"] = None, "Not started"
    same(mock["worklist_filtered"], filt)


def test_encounter_and_patient(mock):
    m = mock["meta"]
    same(mock["encounter"], get(f"/api/encounters/{m['encId']}"))
    same(mock["patient"], get(f"/api/patients/{m['patientId']}"))


def test_followups_list(mock):
    ids = {f["id"] for f in mock["followups"]}
    same(mock["followups"], [f for f in get("/api/followups") if f["id"] in ids])


# The mock data is frozen at the original timeline (19,800 rows ending 27 Nov 2026). The live DB also has the
# 75-row demo extension (backend/extend_demo.py, 28 Nov - 7 Dec), so compare over the mock's own window.
MOCK_END = "2026-11-27"
# extend_demo moved sim_today 27 Nov -> 7 Dec, so the 27 Nov rows now count as "past" in the follow-up effect;
# the pipeline never simulated contact for that day (it was "today" then). Known, documented difference.
FOLLOWUP_EFFECT = ("followups_eligible", "not_contacted", "high_not_contacted")


def _window(d, drop=()):
    return {k: v for k, v in d.items() if k not in ("from", "to", *drop)}


def test_analyst_pages(mock):
    same(_window(mock["overview"], FOLLOWUP_EFFECT), _window(get(f"/api/overview?to={MOCK_END}"), FOLLOWUP_EFFECT))
    same(mock["overview_range"], get("/api/overview?from=2026-10-01&to=2026-10-31"))
    same(mock["missed"], _window(get(f"/api/analytics/missed?to={MOCK_END}")))
    same(mock["subgroups_age"], get("/api/analytics/subgroups?group=age"))
    same(mock["subgroups_race"], get("/api/analytics/subgroups?group=race"))
    same(mock["combos"], get("/api/analytics/diagnosis-combos?min_n=100"))
    live = get("/api/cohorts?age=[70-80)&diag_group=Circulatory&prior_inpatient=2%2B&los_min=3")
    same(mock["cohorts"]["cohort"], live["cohort"])
    assert live["everyone"]["n"] == mock["cohorts"]["everyone"]["n"] + 75    # baseline includes the extension rows


def test_static(mock):
    same(mock["profiles"], get("/api/analytics/profiles"))
    same(mock["factors"], get("/api/analytics/factors"))
    same(_window(mock["model_info"], ("sim_today",)), _window(get("/api/model-info"), ("sim_today",)))
    assert get("/api/model-info")["sim_today"] == "2026-12-07"     # moved by extend_demo; metrics unchanged
    same(mock["staff"], get("/api/staff"))


def test_followup_flow():
    wl = get("/api/worklist?date=2026-11-27&capacity=30")
    row = next(r for r in wl["rows"] if not r["followup_id"] and r["tier"] == "High")
    pid = row["prediction_id"]
    try:
        _followup_flow(pid)
    finally:   # always clean up, even when an assertion fails
        from backend.db import engine
        with engine.begin() as c:
            fids = [r[0] for r in c.execute(text("SELECT followup_id FROM followups WHERE prediction_id = :p"), {"p": pid})]
            for f in fids:
                c.execute(text("DELETE FROM followup_events WHERE followup_id = :f"), {"f": f})
                c.execute(text("DELETE FROM followups WHERE followup_id = :f"), {"f": f})


def _followup_flow(pid):
    # changing the suggested action without a reason is refused
    r = client.post("/api/followups", headers=_HDR, json={"prediction_id": pid, "action_type": "Community nurse home visit",
                                            "assigned_to": "s01"})
    assert r.status_code == 400
    r = client.post("/api/followups", headers=_HDR, json={"prediction_id": pid, "action_type": "Community nurse home visit",
                                            "assigned_to": "s01", "override_reason": "Lives alone, no phone"})
    assert r.status_code == 201, r.text
    fu = r.json()
    assert fu["status"] == "assigned" and fu["events"][0]["event_type"] == "Created"
    assert client.post("/api/followups", headers=_HDR, json={"prediction_id": pid, "action_type": "x",
                                               "override_reason": "y"}).status_code == 409
    fu = client.post(f"/api/followups/{fu['id']}/events", headers=_HDR,
                     json={"event_type": "Reached", "note": "spoke to daughter", "staff_id": "s01"}).json()
    assert fu["status"] == "in_progress" and fu["events"][0]["event_type"] == "Reached"
    row = next(r for r in get("/api/worklist?date=2026-11-27&capacity=30")["rows"] if r["prediction_id"] == pid)
    assert row["followup_status"] == "Reached"
    mine = get("/api/followups?assigned_to=s01")
    assert any(f["id"] == fu["id"] and f["last_event"] == "Reached" for f in mine)
    fu = client.patch(f"/api/followups/{fu['id']}", headers=_HDR, json={"status": "done"}).json()
    assert fu["status"] == "done"


def test_errors():
    assert client.get("/api/encounters/1", headers=_HDR).status_code == 404
    assert client.get("/api/encounters/1").status_code == 401
    assert client.post("/api/followups/f999/events", headers=_HDR, json={"event_type": "Reached"}).status_code == 404
    assert client.get("/health").json()["database"] == "connected"
