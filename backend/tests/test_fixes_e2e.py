"""End-to-end checks for the December fixes (auth/RBAC, registration -> worklist,
medication scoring, soft delete, live analytics, dates, error messages).

Runs against the real database through the FastAPI app, like the other suites.
Everything it creates (staff rows, accounts, patients, encounters, follow-ups) uses
a unique prefix and is removed afterwards; historical rows are only read, except one
admin delete+restore round-trip on a dataset encounter, which is reverted.
Run:  python -m pytest backend/tests/test_fixes_e2e.py -v
"""
import uuid
from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import bindparam, text

from backend import accounts
from backend.db import MEDICATION_DB_COLS, engine
from backend.main import app

client = TestClient(app)
TAG = uuid.uuid4().hex[:5]
PREFIX = f"fx{TAG}_"
PW = "Str0ngPass99x"
S_A, S_B, S_C, S_D = f"za{TAG}"[:8], f"zb{TAG}"[:8], f"zc{TAG}"[:8], f"zd{TAG}"[:8]   # Personnel IDs (staff rows)
TODAY = date.today().isoformat()
_enc, _pat, _accts = [], [], {}

BASE = dict(age="[70-80)", gender="Female", race="Caucasian", admission_type_id=1, admission_source_id=7,
            discharge_disposition_id=1, time_in_hospital=6, num_lab_procedures=44, num_procedures=1,
            num_medications=18, number_outpatient=0, number_emergency=1, number_inpatient=1,
            number_diagnoses=9, diag_1="428", diag_2="250.02", diag_3="401", A1Cresult=">8",
            medical_specialty="InternalMedicine")


def h(tok):
    return {"Authorization": f"Bearer {tok}"}


def phone(i):
    return f"9{(int(TAG, 16) % 10**6):06d}{i:03d}"


def mk(role, staff_id=None, key=None):
    a = accounts.create_account(username=f"{PREFIX}{key or role.replace(' ', '').lower()}", full_name=f"FX {key or role}",
                                role=role, password=PW, staff_id=staff_id, status="active", is_verified=True)
    _accts[key or role] = a
    return a


_an_tok = {}


def an():
    """Headers for the analyst session (analytics endpoints are analyst-only)."""
    if "t" not in _an_tok:
        _an_tok["t"] = tok("analyst")
    return h(_an_tok["t"])


def tok(key, by="username"):
    a = _accts[key]
    body = {"personnel_id": a["staff_id"], "password": PW} if by == "personnel" else \
        {"username": a["username"], "password": PW}
    r = client.post("/api/auth/login", json=body)
    assert r.status_code == 200, r.text
    return r.json()["token"]


@pytest.fixture(scope="module", autouse=True)
def setup_and_cleanup():
    with engine.begin() as c:
        for sid, name in ((S_A, "FX Nurse A"), (S_B, "FX Nurse B"), (S_C, "FX Coordinator"),
                          (S_D, "FX Coordinator 2")):
            c.execute(text("INSERT INTO staff (staff_id, name, role) VALUES (:s, :n, 'Test')"), {"s": sid, "n": name})
    mk("Nurse", S_A, "nurseA")
    mk("Nurse", S_B, "nurseB")
    mk("Care Coordinator", S_C, "cc")
    mk("Care Coordinator", S_D, "cc2")
    mk("Administrator", None, "admin")
    mk("Quality Improvement Analyst", None, "analyst")
    yield
    exp = bindparam("i", expanding=True)
    ids = [a["account_id"] for a in _accts.values()]
    with engine.begin() as c:
        fids = [r[0] for r in c.execute(text(
            "SELECT followup_id FROM followups WHERE created_by IN :i OR encounter_id IN :e").bindparams(
            exp, bindparam("e", expanding=True)), {"i": ids, "e": _enc or [0]})]
        if fids:
            f = bindparam("f", expanding=True)
            c.execute(text("DELETE FROM followup_events WHERE followup_id IN :f").bindparams(f), {"f": fids})
            c.execute(text("DELETE FROM followups WHERE followup_id IN :f").bindparams(f), {"f": fids})
        if _enc:
            c.execute(text("DELETE FROM predictions WHERE encounter_id IN :i").bindparams(exp), {"i": _enc})
            c.execute(text("DELETE FROM encounters WHERE encounter_id IN :i").bindparams(exp), {"i": _enc})
        if _pat:
            c.execute(text("DELETE FROM patients WHERE patient_nbr IN :i").bindparams(exp), {"i": _pat})
        c.execute(text("UPDATE encounters SET deleted_by = NULL WHERE deleted_by IN :i").bindparams(exp), {"i": ids})
        c.execute(text("DELETE FROM sessions WHERE account_id IN :i").bindparams(exp), {"i": ids})
        c.execute(text("DELETE FROM staff_accounts WHERE account_id IN :i").bindparams(exp), {"i": ids})
        c.execute(text("DELETE FROM staff WHERE staff_id IN (:a, :b, :c, :d)"),
                  {"a": S_A, "b": S_B, "c": S_C, "d": S_D})
        c.execute(text("DELETE FROM audit_log WHERE actor_username LIKE :p"), {"p": PREFIX + "%"})


def register(token, body, expect=201):
    r = client.post("/api/patients/register", headers=h(token), json=body)
    assert r.status_code == expect, r.text
    if r.status_code == 201:
        _enc.append(r.json()["encounter_id"])
        if r.json()["new_patient"]:
            _pat.append(r.json()["patient_nbr"])
    return r.json()


MEDS_NONE = {}
MEDS_SOME = {"insulin": "Up", "metformin": "Steady", "glipizide": "Down"}


# ------------------------------------------------------------ 1. auth ---------
def test_sign_in_with_personnel_id_and_session_validation():
    t = tok("nurseA", by="personnel")
    me = client.get("/api/auth/me", headers=h(t))
    assert me.status_code == 200 and me.json()["personnel_id"] == S_A
    assert "password_hash" not in me.text
    bad = client.post("/api/auth/login", json={"personnel_id": S_A, "password": "wrong-pass-1"})
    assert bad.status_code == 401 and bad.json()["detail"] == "Incorrect Personnel ID or password."
    assert client.post("/api/auth/logout", headers=h(t)).status_code == 200
    assert client.get("/api/auth/me", headers=h(t)).status_code == 401


def test_patient_data_requires_sign_in():
    for path in ("/api/followups", "/api/followups/stats", "/api/encounters/30514074", "/api/patients/135",
                 "/api/patients/135/contact", "/api/staff"):
        r = client.get(path)
        assert r.status_code == 401 and "sign in" in r.json()["detail"].lower(), path


def test_guest_worklist_is_read_only_and_de_identified():
    from backend.main import GUEST_FIELDS
    r = client.get("/api/worklist?date=2026-11-27")
    assert r.status_code == 200
    wl = r.json()
    assert wl["read_only"] is True and wl["summary"]["discharges"] >= 300
    assert all(set(row) == set(GUEST_FIELDS) for row in wl["rows"])          # nothing personal, no follow-ups
    assert "assigned_within_capacity" not in wl["summary"]
    # a forged/expired token is treated as a guest, never as staff
    assert client.get("/api/worklist?date=2026-11-27", headers=h("not-a-real-token")).json()["read_only"] is True
    # no management action without signing in
    assert client.post("/api/followups", json={"prediction_id": 1, "action_type": "Call"}).status_code == 401
    assert client.post("/api/patients/register", json={}).status_code == 401
    assert client.delete("/api/encounters/1").status_code == 401
    assert client.get("/api/admin/accounts").status_code == 401


def test_analysis_section_is_analyst_only():
    paths = ("/api/overview", "/api/analytics/missed", "/api/analytics/subgroups?group=age",
             "/api/analytics/diagnosis-combos", "/api/cohorts", "/api/analytics/profiles", "/api/analytics/factors")
    staff_hdrs = {key: h(tok(key)) for key in ("admin", "nurseA", "cc")}
    for p in paths:
        assert client.get(p).status_code == 401, p                          # guest
        for key, hdr in staff_hdrs.items():
            assert client.get(p, headers=hdr).status_code == 403, (p, key)
        assert client.get(p, headers=an()).status_code == 200, p
    # analyst: no Care Coordinator features beyond the guest view
    assert client.get("/api/worklist?date=2026-11-27", headers=an()).json()["read_only"] is True
    for p in ("/api/followups", "/api/followups/stats", "/api/staff", "/api/patients/135/contact"):
        assert client.get(p, headers=an()).status_code == 403, p
    assert client.post("/api/followups", headers=an(), json={"prediction_id": 1, "action_type": "Call"}).status_code == 403


def test_admin_personnel_view_has_no_secrets():
    t = tok("admin")
    r = client.get("/api/admin/personnel", headers=h(t))
    assert r.status_code == 200
    body = r.text
    assert "argon2" not in body and "password_hash" not in body and "token" not in body
    mine = next(a for a in r.json()["accounts"] if a["staff_id"] == S_A)
    assert mine["role"] == "Nurse" and set(mine["assignments"]) == {"total", "open", "done"}
    assert client.get("/api/admin/personnel", headers=h(tok("nurseA"))).status_code == 403
    assert client.get("/api/admin/personnel", headers=h(tok("cc"))).status_code == 403


def test_password_reset_and_self_change():
    admin, old = tok("admin"), tok("nurseB")
    acct_id = _accts["nurseB"]["account_id"]
    r = client.post(f"/api/admin/accounts/{acct_id}/password", headers=h(admin), json={"password": "Reset1Pass99"})
    assert r.status_code == 200
    assert client.get("/api/auth/me", headers=h(old)).status_code == 401          # signed out everywhere
    t = client.post("/api/auth/login", json={"personnel_id": S_B, "password": "Reset1Pass99"}).json()["token"]
    r = client.post("/api/auth/password", headers=h(t), json={"current_password": "Reset1Pass99", "new_password": PW})
    assert r.status_code == 200
    assert client.get("/api/auth/me", headers=h(t)).status_code == 200            # current session kept
    assert client.post("/api/auth/password", headers=h(t),
                       json={"current_password": "nope", "new_password": "Another1Pass"}).status_code == 400


# --------------------------------------------- 2/4. registration + medications --
def _expected_probability(row):
    """Independent re-implementation of the Random_forest.py feature engineering."""
    import model_utils as mu
    meds = [m.replace("-", "_") for m in mu.MEDICATION_COLUMNS]
    vals = [row["medications"].get(m, "No") for m in meds]
    f = {k: row.get(k, np.nan) for k in ("age", "time_in_hospital", "num_lab_procedures", "num_procedures",
                                         "num_medications", "number_outpatient", "number_emergency",
                                         "number_inpatient", "number_diagnoses", "medical_specialty")}
    f.update(admission_type_id=str(row["admission_type_id"]), admission_source_id=str(row["admission_source_id"]),
             discharge_disposition_id=str(row["discharge_disposition_id"]),
             total_previous_visits=row["number_outpatient"] + row["number_emergency"] + row["number_inpatient"],
             has_previous_admission=int(row["number_inpatient"] > 0),
             diag_1_grp=mu.icd9_group(row["diag_1"]), diag_2_grp=mu.icd9_group(row.get("diag_2", np.nan)),
             diag_3_grp=mu.icd9_group(row.get("diag_3", np.nan)),
             n_meds_changed=sum(v in ("Up", "Down") for v in vals), n_meds_active=sum(v != "No" for v in vals))
    X = pd.DataFrame([f])[mu.MODEL_COLUMNS]
    return round(float(mu.model.predict_proba(X)[0, 1]), 4), f["n_meds_active"], f["n_meds_changed"]


@pytest.mark.parametrize("meds", [
    {}, {"insulin": "Steady"}, MEDS_SOME,
    {"insulin": "Up", "metformin": "Up", "glyburide-metformin": "Down", "pioglitazone": "Steady", "glimepiride": "Steady"},
])
def test_medications_feed_the_model_exactly(meds):
    t = tok("cc")
    body = {**BASE, "full_name": f"{PREFIX}Med {len(meds)}", "phone_number": phone(10 + len(meds)), "medications": meds}
    res = register(t, body)
    assert res["prediction"]["status"] == "scored"
    norm = {k.replace("-", "_"): v for k, v in meds.items()}
    exp_p, exp_active, exp_changed = _expected_probability({**body, "medications": norm})
    assert res["model_inputs"] == {"n_meds_active": exp_active, "n_meds_changed": exp_changed}
    assert res["prediction"]["probability"] == pytest.approx(exp_p, abs=1e-4)
    with engine.connect() as c:
        e = c.execute(text("SELECT * FROM encounters WHERE encounter_id = :e"), {"e": res["encounter_id"]}).mappings().one()
        p = c.execute(text("SELECT * FROM predictions WHERE encounter_id = :e"), {"e": res["encounter_id"]}).mappings().one()
    for k, v in norm.items():
        assert e[k] == v
    assert e["diabetesMed"] == ("Yes" if meds else "No")
    assert e["readmit_30"] is None                                       # outcome unknown, not "no"
    assert "readmitted_30d" not in p and "meds_active" not in p          # not copied onto predictions (0003)
    assert p["discharge_date"] == TODAY and p["scored_at"] is not None
    assert sum(e[m] != "No" for m in MEDICATION_DB_COLS) == exp_active


def test_medication_combinations_change_the_score():
    t = tok("cc")
    probs = []
    for i, meds in enumerate(({}, {"insulin": "Up", "metformin": "Down", "glipizide": "Up", "glyburide": "Steady"})):
        res = register(t, {**BASE, "number_inpatient": 3, "full_name": f"{PREFIX}Combo{i}",
                           "phone_number": phone(40 + i), "medications": meds})
        probs.append(res["prediction"]["probability"])
    assert probs[0] != probs[1]


def test_missing_medications_is_incomplete_not_defaulted():
    res = register(tok("cc"), {**BASE, "full_name": f"{PREFIX}NoMeds", "phone_number": phone(50)})
    assert res["prediction"]["status"] == "incomplete-data"
    assert "diabetes medications" in res["prediction"]["missing_fields"]


@pytest.mark.parametrize("patch,needle", [
    ({"medications": {"insulin": "Sometimes"}}, "insulin"),
    ({"medications": {"aspirin": "Up"}}, "Unknown diabetes medication"),
    ({"diag_1": "hello"}, "ICD-9"),
    ({"discharge_disposition_id": 11}, "died"),
    ({"discharge_date": (date.today() + timedelta(days=2)).isoformat()}, "future"),
    ({"age": "[200-300)"}, "Age band"),
    ({"time_in_hospital": "abc"}, "Length of stay"),
])
def test_registration_validation_is_friendly(patch, needle):
    r = client.post("/api/patients/register", headers=h(tok("cc")),
                    json={**BASE, "phone_number": phone(60), "medications": {}, **patch})
    assert r.status_code == 422, r.text
    msg = r.json()["detail"]
    assert needle.lower() in msg.lower()
    assert "Traceback" not in msg and "pydantic" not in msg and ".py" not in msg


def test_new_patient_appears_in_general_worklist_and_duplicates_blocked():
    t = tok("cc")
    res = register(t, {**BASE, "full_name": f"{PREFIX}Worklist", "phone_number": phone(70), "medications": MEDS_SOME})
    wl = client.get("/api/worklist", headers=h(tok("nurseB"))).json()     # default date, unassigned nurse
    assert wl["date"] == TODAY and wl["today"] == TODAY
    row = next(r for r in wl["rows"] if r["encounter_id"] == res["encounter_id"])
    assert row["source"] == "registered" and row["followup_status"] == "Not started"
    ranks = [r["probability"] for r in wl["rows"]]
    assert ranks == sorted(ranks, reverse=True)
    # same person again -> duplicate patient; same admission again -> duplicate encounter
    register(t, {**BASE, "full_name": f"{PREFIX}Worklist", "phone_number": phone(70), "medications": {}}, expect=409)
    register(t, {**BASE, "patient_nbr": res["patient_nbr"], "medications": MEDS_SOME}, expect=409)
    # a genuinely new admission for the same patient is fine
    again = register(t, {**BASE, "patient_nbr": res["patient_nbr"], "time_in_hospital": 3, "medications": {}})
    assert again["patient_nbr"] == res["patient_nbr"] and not again["new_patient"]


def test_general_worklist_is_not_limited_to_assignments():
    wl = client.get("/api/worklist?date=2026-11-27&capacity=30", headers=h(tok("nurseB")))
    assert wl.status_code == 200 and wl.json()["summary"]["discharges"] >= 300
    assert wl.json()["simulated"] is True
    assert "followup_status" in wl.json()["rows"][0] and wl.json()["read_only"] is False   # full view for staff


# --------------------------------------------- 1. My follow-ups privacy -------
def _fu_target():
    res = register(tok("cc"), {**BASE, "full_name": f"{PREFIX}FU{len(_enc)}", "phone_number": phone(80 + len(_enc)),
                               "number_inpatient": 4, "medications": MEDS_SOME})
    return res


def test_my_followups_only_own_and_private():
    cc, a, b, admin = tok("cc"), tok("nurseA"), tok("nurseB"), tok("admin")
    res = _fu_target()
    enc = client.get(f"/api/encounters/{res['encounter_id']}", headers=h(cc)).json()
    from backend.settings import SUGGESTED_ACTIONS
    r = client.post("/api/followups", headers=h(admin), json={
        "prediction_id": enc["prediction_id"], "action_type": SUGGESTED_ACTIONS[enc["tier"]], "assigned_to": S_A})
    assert r.status_code == 201, r.text
    fid = r.json()["id"]
    assert r.json()["created_at"].startswith(TODAY)                           # real date, not simulated
    ev = client.post(f"/api/followups/{fid}/events", headers=h(a), json={"event_type": "Reached", "note": "secret note"})
    assert ev.status_code == 201 and ev.json()["events"][0]["staff_id"] == S_A
    assert any(f["id"] == fid for f in client.get("/api/followups", headers=h(a)).json())
    assert all(f["assigned_to"] == S_A for f in client.get("/api/followups", headers=h(a)).json())
    assert not any(f["id"] == fid for f in client.get("/api/followups", headers=h(b)).json())
    # tampering with the request does not help
    assert client.get(f"/api/followups?assigned_to={S_A}", headers=h(b)).status_code == 403
    assert client.post(f"/api/followups/{fid}/events", headers=h(b), json={"event_type": "Closed"}).status_code == 403
    assert client.patch(f"/api/followups/{fid}", headers=h(b), json={"status": "done"}).status_code == 403
    assert client.patch(f"/api/followups/{fid}", headers=h(b), json={"assigned_to": S_B}).status_code == 403
    seen_by_b = client.get(f"/api/encounters/{res['encounter_id']}", headers=h(b)).json()["followup"]
    assert seen_by_b["restricted"] and seen_by_b["events"] == [] and "secret note" not in str(seen_by_b)
    # admin can see anyone's
    assert any(f["id"] == fid for f in client.get(f"/api/followups?assigned_to={S_A}", headers=h(admin)).json())
    # nurses can't assign to someone else
    other = _fu_target()
    pid = client.get(f"/api/encounters/{other['encounter_id']}", headers=h(b)).json()
    r = client.post("/api/followups", headers=h(b), json={"prediction_id": pid["prediction_id"],
                                                          "action_type": SUGGESTED_ACTIONS[pid["tier"]], "assigned_to": S_A})
    assert r.status_code == 403
    r = client.post("/api/followups", headers=h(b), json={"prediction_id": pid["prediction_id"],
                                                          "action_type": SUGGESTED_ACTIONS[pid["tier"]]})
    assert r.status_code == 201 and r.json()["assigned_to"] == S_B


def test_coordinator_cannot_assign_or_manage_another_coordinators_followups():
    """Assignment ownership: a Care Coordinator works only on follow-ups assigned to them."""
    from backend.settings import SUGGESTED_ACTIONS
    cc, cc2, admin = tok("cc"), tok("cc2"), tok("admin")
    enc = client.get(f"/api/encounters/{_fu_target()['encounter_id']}", headers=h(cc)).json()
    assert enc["permissions"]["can_assign_others"] is False
    body = {"prediction_id": enc["prediction_id"], "action_type": SUGGESTED_ACTIONS[enc["tier"]]}
    # cannot assign to another coordinator (or anyone else), whatever the request says
    for other in (S_D, S_A):
        r = client.post("/api/followups", headers=h(cc), json={**body, "assigned_to": other})
        assert r.status_code == 403, r.text
    with engine.connect() as c:
        n = c.execute(text("SELECT COUNT(*) FROM audit_log WHERE action = 'access.denied' AND actor_username = :u "
                           "AND detail LIKE '%assign_other%'"), {"u": _accts["cc"]["username"]}).scalar()
    assert n >= 2
    # taking it themselves works (explicitly or by default)
    r = client.post("/api/followups", headers=h(cc), json={**body, "assigned_to": S_C})
    assert r.status_code == 201 and r.json()["assigned_to"] == S_C
    fid = r.json()["id"]
    # ...but they cannot hand it over to another coordinator afterwards
    assert client.patch(f"/api/followups/{fid}", headers=h(cc), json={"assigned_to": S_D}).status_code == 403
    assert client.patch(f"/api/followups/{fid}", headers=h(cc), json={"assigned_to": None}).status_code == 403
    # the other coordinator cannot manage it, take it over or log on it
    assert client.patch(f"/api/followups/{fid}", headers=h(cc2), json={"status": "done"}).status_code == 403
    assert client.patch(f"/api/followups/{fid}", headers=h(cc2), json={"assigned_to": S_D}).status_code == 403
    assert client.post(f"/api/followups/{fid}/events", headers=h(cc2), json={"event_type": "Closed"}).status_code == 403
    # the owner manages their own
    assert client.patch(f"/api/followups/{fid}", headers=h(cc), json={"status": "in_progress"}).json()["status"] == "in_progress"
    # an administrator can still reassign; then the original coordinator no longer manages it
    r = client.patch(f"/api/followups/{fid}", headers=h(admin), json={"assigned_to": S_D})
    assert r.status_code == 200 and r.json()["assigned_to"] == S_D
    assert client.patch(f"/api/followups/{fid}", headers=h(cc), json={"status": "done"}).status_code == 403
    assert client.patch(f"/api/followups/{fid}", headers=h(cc2), json={"status": "done"}).json()["status"] == "done"
    # admin view of the encounter offers assigning to others
    assert client.get(f"/api/encounters/{enc['encounter_id']}", headers=h(admin)).json()["permissions"]["can_assign_others"]


def test_followup_changes_update_live_stats():
    cc, a = tok("cc"), tok("nurseA")
    before = client.get("/api/overview", headers=an()).json()["operations"]
    mine0 = client.get("/api/followups/stats", headers=h(a)).json()["mine"]
    res = _fu_target()
    enc = client.get(f"/api/encounters/{res['encounter_id']}", headers=h(cc)).json()
    from backend.settings import SUGGESTED_ACTIONS
    fid = client.post("/api/followups", headers=h(tok("admin")), json={
        "prediction_id": enc["prediction_id"], "action_type": SUGGESTED_ACTIONS[enc["tier"]], "assigned_to": S_A}).json()["id"]
    mid = client.get("/api/overview", headers=an()).json()["operations"]
    assert mid["followups_assigned"] == before["followups_assigned"] + 1
    assert mid["followups_total"] == before["followups_total"] + 1
    client.post(f"/api/followups/{fid}/events", headers=h(a), json={"event_type": "Closed"})
    after = client.get("/api/overview", headers=an()).json()["operations"]
    assert after["followups_done"] == before["followups_done"] + 1
    assert after["followups_assigned"] == before["followups_assigned"]
    mine1 = client.get("/api/followups/stats", headers=h(a)).json()["mine"]
    assert mine1["total"] == mine0["total"] + 1 and mine1["done"] == mine0["done"] + 1


# --------------------------------------------- 3. deletion --------------------
def test_encounter_delete_keeps_patient_and_other_encounters():
    cc = tok("cc")
    first = register(cc, {**BASE, "full_name": f"{PREFIX}Del", "phone_number": phone(120), "medications": MEDS_SOME})
    second = register(cc, {**BASE, "patient_nbr": first["patient_nbr"], "time_in_hospital": 2, "medications": {}})
    ov0 = client.get(f"/api/overview?to={TODAY}", headers=an()).json()
    r = client.request("DELETE", f"/api/encounters/{first['encounter_id']}", headers=h(cc), json={"reason": "entered twice"})
    assert r.status_code == 200, r.text
    assert client.get(f"/api/encounters/{first['encounter_id']}", headers=h(cc)).status_code == 404
    assert client.get(f"/api/encounters/{second['encounter_id']}", headers=h(cc)).status_code == 200
    hist = client.get(f"/api/patients/{first['patient_nbr']}", headers=h(cc)).json()["encounters"]
    assert [e["encounter_id"] for e in hist if e["encounter_id"] in (first["encounter_id"], second["encounter_id"])] == [second["encounter_id"]]
    wl = client.get("/api/worklist", headers=h(cc)).json()["rows"]
    assert first["encounter_id"] not in {x["encounter_id"] for x in wl}
    assert second["encounter_id"] in {x["encounter_id"] for x in wl}
    assert client.get(f"/api/overview?to={TODAY}", headers=an()).json()["n"] == ov0["n"] - 1
    with engine.connect() as c:   # soft: rows and prediction still there, with who/when
        e = c.execute(text("SELECT deleted_at, deleted_by, delete_reason, deleted_via FROM encounters WHERE encounter_id = :e"),
                      {"e": first["encounter_id"]}).mappings().one()
        assert e["deleted_at"] and e["deleted_by"] == _accts["cc"]["account_id"] and e["deleted_via"] == "encounter"
        assert c.execute(text("SELECT COUNT(*) FROM predictions WHERE encounter_id = :e"), {"e": first["encounter_id"]}).scalar() == 1
        assert c.execute(text("SELECT COUNT(*) FROM audit_log WHERE action = 'encounter.delete' AND target_id = :e"),
                         {"e": str(first["encounter_id"])}).scalar() == 1
    assert client.request("DELETE", f"/api/encounters/{first['encounter_id']}", headers=h(cc)).status_code == 409


def test_patient_delete_hides_everything_and_admin_restores():
    cc, admin = tok("cc"), tok("admin")
    p = register(cc, {**BASE, "full_name": f"{PREFIX}PatDel", "phone_number": phone(130), "medications": MEDS_SOME})
    e2 = register(cc, {**BASE, "patient_nbr": p["patient_nbr"], "time_in_hospital": 9, "medications": {}})
    e3 = register(cc, {**BASE, "patient_nbr": p["patient_nbr"], "time_in_hospital": 11, "medications": {}})
    client.request("DELETE", f"/api/encounters/{e3['encounter_id']}", headers=h(cc))      # deleted on its own first
    r = client.request("DELETE", f"/api/patients/{p['patient_nbr']}", headers=h(cc), json={"reason": "test"})
    assert r.status_code == 200 and r.json()["encounters_hidden"] == 2
    for e in (p, e2):
        assert client.get(f"/api/encounters/{e['encounter_id']}", headers=h(cc)).status_code == 404
    assert client.get(f"/api/patients/{p['patient_nbr']}", headers=h(cc)).status_code == 404
    deleted = client.get("/api/admin/deleted", headers=h(admin)).json()
    assert any(x["patient_nbr"] == p["patient_nbr"] for x in deleted["patients"])
    assert client.post(f"/api/patients/{p['patient_nbr']}/restore", headers=h(cc)).status_code == 403
    r = client.post(f"/api/patients/{p['patient_nbr']}/restore", headers=h(admin))
    assert r.status_code == 200 and r.json()["encounters_restored"] == 2
    assert client.get(f"/api/encounters/{e2['encounter_id']}", headers=h(cc)).status_code == 200
    assert client.get(f"/api/encounters/{e3['encounter_id']}", headers=h(cc)).status_code == 404   # stays deleted
    assert client.post(f"/api/encounters/{e3['encounter_id']}/restore", headers=h(admin)).status_code == 200


def test_unauthorised_deletion_is_refused():
    cc, b, analyst, admin = tok("cc"), tok("nurseB"), tok("analyst"), tok("admin")
    mine = register(cc, {**BASE, "full_name": f"{PREFIX}NotYours", "phone_number": phone(140), "medications": {}})
    assert client.request("DELETE", f"/api/encounters/{mine['encounter_id']}", headers=h(b)).status_code == 403
    assert client.request("DELETE", f"/api/patients/{mine['patient_nbr']}", headers=h(b)).status_code == 403
    assert client.request("DELETE", f"/api/encounters/{mine['encounter_id']}", headers=h(analyst)).status_code == 403
    assert client.request("DELETE", "/api/encounters/30514074", headers=h(cc)).status_code == 403   # dataset record
    perms = client.get(f"/api/encounters/{mine['encounter_id']}", headers=h(b)).json()["permissions"]
    assert not perms["can_delete_encounter"] and not perms["can_delete_patient"]
    perms = client.get(f"/api/encounters/{mine['encounter_id']}", headers=h(cc)).json()["permissions"]
    assert perms["can_delete_encounter"] and perms["can_delete_patient"]


def test_admin_delete_of_dataset_record_updates_analytics_and_restores():
    admin = tok("admin")
    wl = client.get("/api/worklist?date=2026-11-20", headers=h(admin)).json()
    target = next(r for r in wl["rows"] if not r["followup_id"])["encounter_id"]
    ov0 = client.get("/api/overview", headers=an()).json()
    assert client.request("DELETE", f"/api/encounters/{target}", headers=h(admin), json={"reason": "fx test"}).status_code == 200
    try:
        ov1 = client.get("/api/overview", headers=an()).json()
        assert ov1["n"] == ov0["n"] - 1 and ov1["operations"]["deleted_encounters"] == ov0["operations"]["deleted_encounters"] + 1
        wl1 = client.get("/api/worklist?date=2026-11-20", headers=h(admin)).json()
        assert wl1["summary"]["discharges"] == wl["summary"]["discharges"] - 1
    finally:
        assert client.post(f"/api/encounters/{target}/restore", headers=h(admin)).status_code == 200
    assert client.get("/api/overview", headers=an()).json()["n"] == ov0["n"]


# --------------------------------------------- 5/7. analytics + dates ---------
def test_new_patients_counted_but_not_as_non_readmissions():
    ov0 = client.get(f"/api/overview?to={TODAY}", headers=an()).json()
    register(tok("cc"), {**BASE, "full_name": f"{PREFIX}Analytics", "phone_number": phone(150), "medications": MEDS_SOME})
    ov1 = client.get(f"/api/overview?to={TODAY}", headers=an()).json()
    assert ov1["n"] == ov0["n"] + 1
    assert ov1["registered"] == ov0["registered"] + 1 and ov1["outcome_pending"] == ov0["outcome_pending"] + 1
    assert ov1["readmitted"] == ov0["readmitted"]
    assert ov1["readmission_rate"] == pytest.approx(ov0["readmission_rate"])       # denominator unchanged
    assert sum(t["n"] for t in ov1["tiers"]) == sum(t["n"] for t in ov0["tiers"]) + 1
    m0 = client.get("/api/analytics/missed", headers=an()).json()
    assert m0["n"] == 19875                    # dataset rows with known outcomes only (19,800 + 75 extension)


def test_calendar_and_outcome_not_revealed():
    cal = client.get("/api/calendar").json()
    assert cal["today"] == TODAY and cal["sim_today"] == "2026-12-07"
    res = register(tok("cc"), {**BASE, "full_name": f"{PREFIX}Outcome", "phone_number": phone(160), "medications": {},
                               "discharge_date": (date.today() - timedelta(days=3)).isoformat()})
    e = client.get(f"/api/encounters/{res['encounter_id']}", headers=h(tok("analyst"))).json()
    assert e["outcome_known"] is False and e["readmitted_30d"] is None
    assert e["discharge_date"] == (date.today() - timedelta(days=3)).isoformat()


def test_demo_extension_dates_and_idempotency():
    """backend/extend_demo.py: the 75 held-out leftovers fill 28 Nov - 7 Dec; a rerun adds nothing."""
    from sqlalchemy import text
    from backend import extend_demo
    from backend.db import engine
    q = ("SELECT p.discharge_date d, COUNT(*) n FROM predictions p JOIN encounters e ON e.encounter_id = p.encounter_id "
         "WHERE e.split <> 'new' AND p.discharge_date > '2026-11-27' GROUP BY d ORDER BY d")
    with engine.connect() as c:
        before = c.execute(text(q)).all()
        test_rows = c.execute(text("SELECT COUNT(*), MAX(p.discharge_date) FROM predictions p JOIN encounters e "
                                   "ON e.encounter_id = p.encounter_id WHERE e.split = 'test'")).one()
    assert [r.d for r in before] == [f"2026-11-{d}" for d in (28, 29, 30)] + [f"2026-12-0{d}" for d in range(1, 8)]
    assert sum(r.n for r in before) == 75 and {r.n for r in before} == {7, 8}
    assert tuple(test_rows) == (19800, "2026-11-27")          # original timeline untouched
    extend_demo.main()                                        # second run: no-op
    with engine.connect() as c:
        assert c.execute(text(q)).all() == before
    wl = client.get("/api/worklist?date=2026-12-01", headers=h(tok("cc"))).json()
    assert wl["summary"]["discharges"] >= 8 and wl["simulated"] is True
    assert sum(r["source"] == "dataset" for r in wl["rows"]) == 8


# --------------------------------------------- 8. errors ----------------------
def test_errors_are_user_friendly():
    t = tok("cc")
    r = client.get("/api/worklist?date=not-a-date", headers=h(t))
    assert r.status_code == 422 and r.json()["detail"] == "Date must be a valid date (YYYY-MM-DD)."
    r = client.post("/api/followups", headers=h(t), json={"prediction_id": "abc"})
    assert r.status_code == 422 and r.json()["detail"].startswith("Please check these fields")
    assert "loc" not in r.text and "pydantic" not in r.text
    assert client.get("/api/encounters/1", headers=h(t)).json()["detail"] == "Encounter not found."


def test_existing_dashboards_still_work():
    for p in ("/api/model-info", "/api/reference", "/api/calendar", "/health"):               # public
        assert client.get(p).status_code == 200, p
    assert client.get("/api/staff", headers=h(tok("cc"))).status_code == 200
    for p in ("/api/overview", "/api/analytics/missed", "/api/analytics/subgroups?group=age",
              "/api/analytics/diagnosis-combos?min_n=20", "/api/cohorts?age=[70-80)", "/api/analytics/profiles",
              "/api/analytics/factors"):
        assert client.get(p, headers=an()).status_code == 200, p


def test_optional_inputs_left_blank_are_imputed_like_training():
    """Blank specialty / secondary diagnoses must reach the model as missing values (-> "Unknown"),
    exactly like missing values in the training CSV - not crash and not be dropped by the encoder."""
    body = {k: v for k, v in BASE.items() if k not in ("medical_specialty", "diag_2", "diag_3")}
    res = register(tok("cc"), {**body, "full_name": f"{PREFIX}Sparse", "phone_number": phone(170), "medications": MEDS_SOME})
    assert res["prediction"]["status"] == "scored"
    exp_p, _, _ = _expected_probability({**body, "medical_specialty": np.nan,
                                          "medications": {k: v for k, v in MEDS_SOME.items()}})
    assert res["prediction"]["probability"] == pytest.approx(exp_p, abs=1e-4)


def test_patient_history_shape_is_the_same_for_every_role():
    res = register(tok("cc"), {**BASE, "full_name": f"{PREFIX}Shape", "phone_number": phone(180), "medications": {}})
    for who in ("cc", "admin", "analyst"):
        enc = client.get(f"/api/patients/{res['patient_nbr']}", headers=h(tok(who))).json()["encounters"]
        assert enc and all(set(e) == {"encounter_id", "length_of_stay", "diag_group", "discharge_destination",
                                      "readmitted", "deleted"} for e in enc)


def test_cohort_age_and_diagnosis_are_single_choice():
    assert client.get("/api/cohorts?age=[70-80)", headers=an()).status_code == 200
    assert client.get("/api/cohorts?diag_group=Diabetes", headers=an()).status_code == 200
    assert client.get("/api/cohorts?age=[70-80),[80-90)", headers=an()).status_code == 422
    assert client.get("/api/cohorts?diag_group=Circulatory,Diabetes", headers=an()).status_code == 422
    # discharge destination stays multi-choice
    assert client.get("/api/cohorts?discharge_destination=Home,Other", headers=an()).status_code == 200


def test_capacity_planner_endpoint_removed():
    assert client.get("/api/analytics/capacity").status_code == 404


def test_diabetes_counted_in_combinations_when_not_primary():
    """Combinations use all three diagnoses, so Diabetes in diag_2/diag_3 is included."""
    combos = {r["combination"]: r["n"] for r in client.get("/api/analytics/diagnosis-combos?min_n=0", headers=an()).json()["rows"]}
    from backend.labels import icd9_group
    with engine.connect() as c:
        rows = c.execute(text("SELECT e.diag_1, e.diag_2, e.diag_3 FROM predictions p JOIN encounters e "
                              "ON e.encounter_id = p.encounter_id WHERE e.split = 'test'")).all()
    secondary = [r for r in rows if icd9_group(r[0]) != "Diabetes" and "Diabetes" in (icd9_group(r[1]), icd9_group(r[2]))]
    assert secondary                                         # the data does have such patients
    with_diabetes = sum(n for k, n in combos.items() if "Diabetes" in k.split(" + "))
    primary_only = sum(icd9_group(r[0]) == "Diabetes" for r in rows)
    assert with_diabetes > primary_only                      # secondary-diagnosis diabetes is counted
    assert any(k != "Diabetes" and "Diabetes" in k.split(" + ") and not k.startswith("Diabetes") for k in combos)


def test_personnel_name_is_stored_once():
    """Renaming a linked account renames the staff record used for assignments (no duplicate copy)."""
    admin = tok("admin")
    acct = _accts["nurseB"]
    r = client.patch(f"/api/admin/accounts/{acct['account_id']}", headers=h(admin), json={"full_name": "FX Renamed B"})
    assert r.status_code == 200, r.text
    assert r.json()["full_name"] == "FX Renamed B"
    assert next(s for s in client.get("/api/staff", headers=h(admin)).json() if s["id"] == S_B)["name"] == "FX Renamed B"
    with engine.connect() as c:
        assert c.execute(text("SELECT full_name FROM staff_accounts WHERE account_id = :a"),
                         {"a": acct["account_id"]}).scalar() is None
    # accounts without a Personnel ID keep their own name
    assert accounts.by_id(_accts["admin"]["account_id"])["full_name"] == "FX admin"
