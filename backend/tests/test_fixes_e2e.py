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
S_E, S_F = f"ze{TAG}"[:8], f"zf{TAG}"[:8]          # nurses whose accounts are inactive / not verified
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
                          (S_D, "FX Coordinator 2"), (S_E, "FX Inactive Nurse"), (S_F, "FX Unverified Nurse")):
            c.execute(text("INSERT INTO staff (staff_id, name, role) VALUES (:s, :n, 'Test')"), {"s": sid, "n": name})
    for key, sid, status, verified in (("nurseE", S_E, "inactive", True), ("nurseF", S_F, "pending", False)):
        _accts[key] = accounts.create_account(username=f"{PREFIX}{key}", full_name=f"FX {key}", role="Nurse",
                                              password=PW, staff_id=sid, status=status, is_verified=verified)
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
        c.execute(text("DELETE FROM staff WHERE staff_id IN :s").bindparams(bindparam("s", expanding=True)),
                  {"s": [S_A, S_B, S_C, S_D, S_E, S_F]})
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


def _enc_of(token, encounter_id):
    return client.get(f"/api/encounters/{encounter_id}", headers=h(token)).json()


def _fu_row(fid):
    with engine.connect() as c:
        fu = c.execute(text("SELECT * FROM followups WHERE followup_id = :f"), {"f": fid}).mappings().one()
        evs = c.execute(text("SELECT event_type, note, staff_id FROM followup_events WHERE followup_id = :f "
                             "ORDER BY event_id"), {"f": fid}).mappings().all()
    return fu, [dict(e) for e in evs]


def test_coordinator_delegates_to_nurse_who_works_and_closes_it():
    """Closed loop: risk -> intervention -> nurse assignment -> outreach -> outcome -> monitoring -> closure."""
    from backend.settings import SUGGESTED_ACTIONS
    cc, a, b, admin = tok("cc"), tok("nurseA"), tok("nurseB"), tok("admin")
    res = _fu_target()
    enc = _enc_of(cc, res["encounter_id"])
    assert enc["permissions"]["can_assign_others"] and enc["permissions"]["can_create_followup"]
    assert enc["tier"] and enc["reasons"]                                 # risk + why, to decide on
    # the assignment list: eligible nurses and the coordinator, nothing about accounts
    people = client.get("/api/followups/assignees", headers=h(cc)).json()
    ids = {p["id"] for p in people}
    assert {S_A, S_B, S_C} <= ids and not ids & {S_D, S_E, S_F}
    assert all(set(p) == {"id", "name", "role", "account_role", "self"} for p in people)
    assert all(p["account_role"] == "Nurse" for p in people if not p["self"])
    assert "password" not in str(people) and "username" not in str(people)

    # 1. intervention + nurse: overriding the suggestion still needs a reason
    body = {"prediction_id": enc["prediction_id"], "action_type": "Community nurse home visit", "assigned_to": S_A}
    assert body["action_type"] != SUGGESTED_ACTIONS[enc["tier"]]
    assert client.post("/api/followups", headers=h(cc), json=body).status_code == 400
    r = client.post("/api/followups", headers=h(cc), json={**body, "override_reason": "Lives alone, prefers a visit"})
    assert r.status_code == 201, r.text
    fid = r.json()["id"]
    assert r.json()["assigned_to"] == S_A and r.json()["status"] == "assigned"
    row, evs = _fu_row(fid)
    assert row["created_by"] == _accts["cc"]["account_id"] and row["assigned_to"] == S_A
    assert evs == [{"event_type": "Created", "note": "Changed from suggestion: Lives alone, prefers a visit",
                    "staff_id": S_C}]                                     # who planned it
    # duplicates are still refused
    assert client.post("/api/followups", headers=h(cc), json={**body, "override_reason": "again"}).status_code == 409

    # 2. the nurse gets it on My follow-ups, with full detail and outcome controls
    mine = next(f for f in client.get("/api/followups", headers=h(a)).json() if f["id"] == fid)
    assert mine["last_event"] == "Assigned" and mine["override_reason"] == "Lives alone, prefers a visit"
    pa = _enc_of(a, res["encounter_id"])
    assert pa["permissions"]["can_log_followup"] and not pa["permissions"]["can_reassign"]
    assert not pa["permissions"]["can_assign_others"] and not pa["followup"].get("restricted")
    assert client.get(f"/api/patients/{res['patient_nbr']}/contact", headers=h(a)).status_code == 200
    pc = _enc_of(cc, res["encounter_id"])
    assert pc["permissions"]["can_reassign"] and not pc["permissions"]["can_log_followup"]

    # 3. another nurse: no details, no changes
    seen = _enc_of(b, res["encounter_id"])["followup"]
    assert seen["restricted"] and seen["events"] == [] and seen["override_reason"] is None
    assert not any(f["id"] == fid for f in client.get("/api/followups", headers=h(b)).json())
    for patch in ({"status": "done"}, {"assigned_to": S_B}, {"due_at": "2030-01-01T09:00:00"}):
        assert client.patch(f"/api/followups/{fid}", headers=h(b), json=patch).status_code == 403, patch
    assert client.post(f"/api/followups/{fid}/events", headers=h(b), json={"event_type": "Attempted"}).status_code == 403
    # ...and the coordinator does not record outcomes on the nurse's behalf
    assert client.post(f"/api/followups/{fid}/events", headers=h(cc), json={"event_type": "Reached"}).status_code == 403
    assert client.patch(f"/api/followups/{fid}", headers=h(cc), json={"status": "done"}).status_code == 403
    assert client.patch(f"/api/followups/{fid}", headers=h(cc), json={"action_type": "x"}).status_code == 403

    # 4/5. the nurse records attempts and outcomes with notes
    for ev, note in (("Attempted", "No answer, voicemail left"), ("Reached", "Spoke to daughter"),
                     ("Appointment booked", "GP review Tuesday")):
        r = client.post(f"/api/followups/{fid}/events", headers=h(a), json={"event_type": ev, "note": note})
        assert r.status_code == 201, r.text
        assert r.json()["status"] == "in_progress" and r.json()["events"][0] == {**r.json()["events"][0],
                                                                               "event_type": ev, "note": note, "staff_id": S_A}
    assert client.patch(f"/api/followups/{fid}", headers=h(a), json={"status": "in_progress"}).status_code == 200
    assert client.patch(f"/api/followups/{fid}", headers=h(a), json={"assigned_to": S_B}).status_code == 403   # no hand-offs
    assert client.post(f"/api/followups/{fid}/events", headers=h(a), json={"event_type": "Texted"}).status_code == 422

    # 7. the coordinator monitors progress, notes and history
    d = next(f for f in client.get("/api/followups?scope=delegated", headers=h(cc)).json() if f["id"] == fid)
    assert d["status"] == "in_progress" and d["last_event"] == "Appointment booked" and d["assigned_to"] == S_A
    assert [e["event_type"] for e in d["events"]] == ["Appointment booked", "Reached", "Attempted", "Created"]
    assert d["events"][1]["note"] == "Spoke to daughter" and d["patient"]["tier"] == enc["tier"]
    assert any(f["id"] == fid for f in client.get(f"/api/followups?assigned_to={S_A}", headers=h(cc)).json())
    assert not any(f["id"] == fid for f in client.get(f"/api/followups?assigned_to={S_B}", headers=h(cc)).json())
    assert not any(f["id"] == fid for f in client.get("/api/followups?scope=mine", headers=h(cc)).json())
    assert client.get("/api/followups?scope=everyone", headers=h(cc)).status_code == 422
    st0 = client.get("/api/followups/stats", headers=h(cc)).json()["delegated"]
    assert st0["in_progress"] >= 1

    # 6. closing it marks it done
    r = client.post(f"/api/followups/{fid}/events", headers=h(a), json={"event_type": "Closed", "note": "Seen by GP"})
    assert r.status_code == 201 and r.json()["status"] == "done"
    st1 = client.get("/api/followups/stats", headers=h(cc)).json()["delegated"]
    assert st1["done"] == st0["done"] + 1 and st1["in_progress"] == st0["in_progress"] - 1
    # a closed follow-up is not reopened by accident
    assert client.post(f"/api/followups/{fid}/events", headers=h(a), json={"event_type": "Reached"}).status_code == 409
    assert client.patch(f"/api/followups/{fid}", headers=h(a), json={"status": "in_progress"}).status_code == 409
    assert client.patch(f"/api/followups/{fid}", headers=h(cc), json={"assigned_to": S_B}).status_code == 409
    assert not _enc_of(a, res["encounter_id"])["permissions"]["can_log_followup"]
    assert not _enc_of(cc, res["encounter_id"])["permissions"]["can_reassign"]

    # 8. persisted: new sessions (sign out, sign in again) see the same state
    for t in (a, cc):
        client.post("/api/auth/logout", headers=h(t))
    a2, cc2 = tok("nurseA", by="personnel"), tok("cc", by="personnel")
    fu_cc = _enc_of(cc2, res["encounter_id"])["followup"]
    assert fu_cc["status"] == "done" and fu_cc["events"][0]["event_type"] == "Closed" and fu_cc["events"][0]["staff_id"] == S_A
    assert next(f for f in client.get("/api/followups", headers=h(a2)).json() if f["id"] == fid)["last_event"] == "Closed"
    row, evs = _fu_row(fid)
    assert row["status"] == "done" and row["assigned_to"] == S_A and row["created_by"] == _accts["cc"]["account_id"]
    assert [e["event_type"] for e in evs] == ["Created", "Attempted", "Reached", "Appointment booked", "Closed"]
    assert {e["staff_id"] for e in evs[1:]} == {S_A}
    # the worklist shows the result too
    wl = client.get(f"/api/worklist?date={TODAY}", headers=h(cc2)).json()
    assert next(x for x in wl["rows"] if x["encounter_id"] == res["encounter_id"])["followup_status"] == "Closed"
    # 11. administrators keep full control (and may reopen)
    assert any(f["id"] == fid for f in client.get(f"/api/followups?assigned_to={S_A}", headers=h(admin)).json())
    assert client.patch(f"/api/followups/{fid}", headers=h(admin), json={"status": "in_progress"}).json()["status"] == "in_progress"


def test_coordinator_assignment_is_limited_to_eligible_nurses():
    from backend.settings import SUGGESTED_ACTIONS
    cc, cc2, a, b, admin = tok("cc"), tok("cc2"), tok("nurseA"), tok("nurseB"), tok("admin")
    enc = _enc_of(cc, _fu_target()["encounter_id"])
    body = {"prediction_id": enc["prediction_id"], "action_type": SUGGESTED_ACTIONS[enc["tier"]]}
    # 10. not another coordinator, not an inactive or unverified nurse, not an unknown ID
    for bad, code in ((S_D, 403), (S_E, 400), (S_F, 400), ("nobody1", 400)):
        r = client.post("/api/followups", headers=h(cc), json={**body, "assigned_to": bad})
        assert r.status_code == code, (bad, r.text)
    assert "active, verified" in client.post("/api/followups", headers=h(cc),
                                             json={**body, "assigned_to": S_E}).json()["detail"]
    with engine.connect() as c:
        n = c.execute(text("SELECT COUNT(*) FROM audit_log WHERE action = 'access.denied' AND actor_username = :u "
                           "AND detail LIKE '%assign_other%'"), {"u": _accts["cc"]["username"]}).scalar()
    assert n >= 1
    # self-assignment still works (default when no assignee is given)
    r = client.post("/api/followups", headers=h(cc), json=body)
    assert r.status_code == 201 and r.json()["assigned_to"] == S_C
    fid = r.json()["id"]
    assert client.patch(f"/api/followups/{fid}", headers=h(cc), json={"status": "in_progress"}).status_code == 200
    # the creator reassigns their open follow-up to a nurse, only to eligible people
    assert client.patch(f"/api/followups/{fid}", headers=h(cc), json={"assigned_to": S_D}).status_code == 403
    assert client.patch(f"/api/followups/{fid}", headers=h(cc), json={"assigned_to": S_E}).status_code == 400
    assert client.patch(f"/api/followups/{fid}", headers=h(cc), json={"assigned_to": None}).status_code == 400
    r = client.patch(f"/api/followups/{fid}", headers=h(cc), json={"assigned_to": S_B})
    assert r.status_code == 200 and r.json()["assigned_to"] == S_B
    with engine.connect() as c:
        det = c.execute(text("SELECT detail FROM audit_log WHERE action = 'followup.update' AND target_id = :f "
                             "ORDER BY audit_id DESC LIMIT 1"), {"f": fid}).scalar()
    assert S_C in det and S_B in det                                      # from -> to is audited
    # once delegated: the coordinator manages the assignment, the nurse the work
    assert client.patch(f"/api/followups/{fid}", headers=h(cc), json={"due_at": "2030-01-02T10:00:00"}).status_code == 200
    assert client.patch(f"/api/followups/{fid}", headers=h(cc), json={"status": "done"}).status_code == 403
    assert client.post(f"/api/followups/{fid}/events", headers=h(b), json={"event_type": "Attempted"}).status_code == 201
    assert client.patch(f"/api/followups/{fid}", headers=h(b), json={"assigned_to": S_A}).status_code == 403
    # the creator may move it to another nurse
    assert client.patch(f"/api/followups/{fid}", headers=h(cc), json={"assigned_to": S_A}).json()["assigned_to"] == S_A
    assert client.post(f"/api/followups/{fid}/events", headers=h(b), json={"event_type": "Reached"}).status_code == 403
    # another coordinator: cannot see the details, manage or log it
    assert not any(f["id"] == fid for f in client.get("/api/followups", headers=h(cc2)).json())
    assert _enc_of(cc2, enc["encounter_id"])["followup"]["restricted"]
    assert client.patch(f"/api/followups/{fid}", headers=h(cc2), json={"assigned_to": S_B}).status_code == 403
    assert client.patch(f"/api/followups/{fid}", headers=h(cc2), json={"status": "done"}).status_code == 403
    assert client.post(f"/api/followups/{fid}/events", headers=h(cc2), json={"event_type": "Closed"}).status_code == 403
    # a coordinator who did NOT create a follow-up cannot reassign it, even when it is assigned to them
    enc2 = _enc_of(cc, _fu_target()["encounter_id"])
    r = client.post("/api/followups", headers=h(admin), json={"prediction_id": enc2["prediction_id"],
                    "action_type": SUGGESTED_ACTIONS[enc2["tier"]], "assigned_to": S_C})
    assert r.status_code == 201
    fid2 = r.json()["id"]
    assert not _enc_of(cc, enc2["encounter_id"])["permissions"]["can_reassign"]
    assert client.patch(f"/api/followups/{fid2}", headers=h(cc), json={"assigned_to": S_A}).status_code == 403
    assert client.post(f"/api/followups/{fid2}/events", headers=h(cc), json={"event_type": "Reached"}).status_code == 201
    # 11. administrators still assign to anyone on the staff list and reassign anything
    r = client.patch(f"/api/followups/{fid2}", headers=h(admin), json={"assigned_to": S_D})
    assert r.status_code == 200 and r.json()["assigned_to"] == S_D
    assert client.patch(f"/api/followups/{fid2}", headers=h(cc2), json={"status": "done"}).json()["status"] == "done"
    assert _enc_of(admin, enc2["encounter_id"])["permissions"]["can_assign_others"]
    admin_people = {p["id"] for p in client.get("/api/followups/assignees", headers=h(admin)).json()}
    assert {S_A, S_B, S_C, S_D} <= admin_people


def test_nurse_cannot_delegate():
    from backend.settings import SUGGESTED_ACTIONS
    b = tok("nurseB")
    enc = _enc_of(b, _fu_target()["encounter_id"])
    assert enc["permissions"]["can_assign_others"] is False
    assert [p["id"] for p in client.get("/api/followups/assignees", headers=h(b)).json()] == [S_B]
    body = {"prediction_id": enc["prediction_id"], "action_type": SUGGESTED_ACTIONS[enc["tier"]]}
    for other in (S_A, S_C):
        r = client.post("/api/followups", headers=h(b), json={**body, "assigned_to": other})
        assert r.status_code == 403 and "yourself" in r.json()["detail"]
    r = client.post("/api/followups", headers=h(b), json=body)
    assert r.status_code == 201 and r.json()["assigned_to"] == S_B
    assert client.get("/api/followups?scope=delegated", headers=h(b)).status_code == 200   # scope is ignored
    assert all(f["assigned_to"] == S_B for f in client.get("/api/followups?scope=delegated", headers=h(b)).json())
    assert "delegated" not in client.get("/api/followups/stats", headers=h(b)).json()
    # analysts have no follow-up features at all
    assert client.get("/api/followups/assignees", headers=an()).status_code == 403
    assert client.get("/api/followups/assignees").status_code == 401


def test_bulk_delegation_to_a_nurse_with_partial_failure():
    """The worklist's bulk action: one request per patient above the line; existing ones are skipped (409)."""
    from backend.settings import SUGGESTED_ACTIONS
    cc, a = tok("cc"), tok("nurseA")
    encs = [_enc_of(cc, _fu_target()["encounter_id"]) for _ in range(3)]
    first = {"prediction_id": encs[0]["prediction_id"], "action_type": SUGGESTED_ACTIONS[encs[0]["tier"]]}
    assert client.post("/api/followups", headers=h(cc), json=first).status_code == 201       # already has one
    codes = [client.post("/api/followups", headers=h(cc), json={
        "prediction_id": e["prediction_id"], "action_type": SUGGESTED_ACTIONS[e["tier"]], "assigned_to": S_A}).status_code
        for e in encs]
    assert codes == [409, 201, 201]
    mine = {f["encounter_id"] for f in client.get("/api/followups", headers=h(a)).json()}
    assert {encs[1]["encounter_id"], encs[2]["encounter_id"]} <= mine and encs[0]["encounter_id"] not in mine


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
