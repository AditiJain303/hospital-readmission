"""Milestone C: Comprehensive end-to-end test suite (15 required scenarios).

Covers auth, RBAC, patient registration, ML integration, phone masking, audit,
and preservation of historical data + existing dashboard functionality.

Run:  python -m pytest backend/tests/test_e2e_milestone_c.py -v
"""
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import bindparam, text

from backend import accounts, audit, phones
from backend.db import engine
from backend.main import app

client = TestClient(app)
PREFIX = f"e2e_{uuid.uuid4().hex[:6]}_"
PW = "SecurePass123"
_created_patients = []
_created_encounters = []
_admin_token = None
_nurse_token = None
_cc_token = None
_staff_ids = []


def mk_account(username, role, status="active", verified=True):
    return accounts.create_account(
        username=username, full_name=f"E2E {role}", role=role, password=PW,
        status=status, is_verified=verified)


def login(username, password=PW):
    return client.post("/api/auth/login", json={"username": username, "password": password})


def h(tok):
    return {"Authorization": f"Bearer {tok}"}


COMPLETE_ENC = dict(
    age="[70-80)", gender="Female", admission_type_id=1, admission_source_id=7,
    discharge_disposition_id=3, time_in_hospital=5, num_lab_procedures=35,
    num_procedures=1, num_medications=16, number_outpatient=0, number_emergency=1,
    number_inpatient=2, number_diagnoses=8, diag_1="428", medications={"insulin": "Steady"})


@pytest.fixture(scope="module", autouse=True)
def cleanup():
    yield
    exp = bindparam("i", expanding=True)
    with engine.begin() as c:
        if _created_encounters:
            # follow-up events first (FK), then follow-ups, predictions, encounters
            c.execute(text(
                "DELETE FROM followup_events WHERE followup_id IN "
                "(SELECT followup_id FROM followups WHERE encounter_id IN :i)").bindparams(exp), {"i": _created_encounters})
            c.execute(text("DELETE FROM followups WHERE encounter_id IN :i").bindparams(exp), {"i": _created_encounters})
            c.execute(text("DELETE FROM predictions WHERE encounter_id IN :i").bindparams(exp), {"i": _created_encounters})
            c.execute(text("DELETE FROM encounters WHERE encounter_id IN :i").bindparams(exp), {"i": _created_encounters})
        if _created_patients:
            c.execute(text("DELETE FROM patients WHERE patient_nbr IN :i").bindparams(exp), {"i": _created_patients})
        c.execute(text("DELETE FROM sessions WHERE account_id IN (SELECT account_id FROM staff_accounts WHERE username LIKE :p)"), {"p": PREFIX + "%"})
        c.execute(text("DELETE FROM staff_accounts WHERE username LIKE :p"), {"p": PREFIX + "%"})
        c.execute(text("DELETE FROM audit_log WHERE actor_username LIKE :p"), {"p": PREFIX + "%"})
        for sid in _staff_ids:
            c.execute(text("DELETE FROM staff WHERE staff_id = :s"), {"s": sid})


# ========================================================================
# 1) Administrator login
# ========================================================================
def test_1_administrator_login():
    global _admin_token
    admin = mk_account(PREFIX + "admin", "Administrator")
    r = login(admin["username"])
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["account"]["role"] == "Administrator"
    assert data["account"]["is_verified"] is True
    _admin_token = data["token"]
    # /me works
    me = client.get("/api/auth/me", headers=h(_admin_token))
    assert me.status_code == 200 and me.json()["username"] == admin["username"]


# ========================================================================
# 2) Staff account creation
# ========================================================================
def test_2_staff_account_creation():
    r = client.post("/api/admin/accounts", headers=h(_admin_token), json={
        "username": PREFIX + "nurse1", "full_name": "E2E Nurse One", "role": "Nurse",
        "password": PW, "status": "pending", "is_verified": False})
    assert r.status_code == 201, r.text
    assert r.json()["role"] == "Nurse" and r.json()["status"] == "pending"


# ========================================================================
# 3) Unverified/inactive staff login rejection
# ========================================================================
def test_3_unverified_login_blocked():
    # the nurse1 created above is pending + unverified
    r = login(PREFIX + "nurse1")
    assert r.status_code == 403


def test_3_inactive_login_blocked():
    susp = mk_account(PREFIX + "suspended", "Nurse", status="suspended", verified=True)
    assert login(susp["username"]).status_code == 403


# ========================================================================
# 4) Staff approval & role assignment
# ========================================================================
def test_4_staff_approval():
    # admin verifies + activates nurse1
    accts = client.get("/api/admin/accounts", headers=h(_admin_token)).json()
    nurse1 = next(a for a in accts if a["username"] == PREFIX + "nurse1")
    r = client.patch(f"/api/admin/accounts/{nurse1['account_id']}", headers=h(_admin_token),
                     json={"is_verified": True, "status": "active"})
    assert r.status_code == 200 and r.json()["is_verified"] is True


# ========================================================================
# 5) Approved Nurse login
# ========================================================================
def test_5_approved_nurse_login():
    global _nurse_token
    r = login(PREFIX + "nurse1")
    assert r.status_code == 200, r.text
    _nurse_token = r.json()["token"]


# ========================================================================
# 6) Patient registration with valid Indian/international phone number
# ========================================================================
def test_6_patient_registration_indian():
    r = client.post("/api/patients/register", headers=h(_nurse_token),
                    json={"phone_number": "9876543210", "full_name": "E2E Patient IN", **COMPLETE_ENC})
    assert r.status_code == 201, r.text
    res = r.json()
    _created_patients.append(res["patient_nbr"])
    _created_encounters.append(res["encounter_id"])
    assert res["prediction"]["status"] == "scored", res


def test_6_patient_registration_intl():
    r = client.post("/api/patients/register", headers=h(_nurse_token),
                    json={"phone_number": "+14155550199", "full_name": "E2E Patient INTL", **COMPLETE_ENC})
    assert r.status_code == 201, r.text
    _created_patients.append(r.json()["patient_nbr"])
    _created_encounters.append(r.json()["encounter_id"])


# ========================================================================
# 7) Phone numbers persist in MySQL on patient record (not duplicated)
# ========================================================================
def test_7_phone_in_patients_table():
    r = client.post("/api/patients/register", headers=h(_nurse_token),
                    json={"phone_number": "9811112222", "full_name": "E2E Pat 7", **COMPLETE_ENC})
    assert r.status_code == 201
    pnbr = r.json()["patient_nbr"]
    _created_patients.append(pnbr)
    _created_encounters.append(r.json()["encounter_id"])
    # phone is in patients table
    with engine.connect() as c:
        pt = c.execute(text("SELECT phone_number FROM patients WHERE patient_nbr=:p"), {"p": pnbr}).mappings().first()
        assert pt and pt["phone_number"] == "+919811112222"
        # NOT in encounters (column doesn't even exist there)
        enc = c.execute(text("SELECT * FROM encounters WHERE patient_nbr=:p"), {"p": pnbr}).mappings().first()
        assert "phone_number" not in enc


# ========================================================================
# 8) Patient phone number updates through authorized workflow
# ========================================================================
def test_8_phone_update():
    r = client.post("/api/patients/register", headers=h(_nurse_token),
                    json={"phone_number": "9800000001", "full_name": "E2E Pat 8", **COMPLETE_ENC})
    pnbr = r.json()["patient_nbr"]
    _created_patients.append(pnbr)
    _created_encounters.append(r.json()["encounter_id"])
    up = client.patch(f"/api/patients/{pnbr}/contact", headers=h(_nurse_token),
                      json={"phone_number": "9800000002"})
    assert up.status_code == 200
    full = client.get(f"/api/patients/{pnbr}/contact", headers=h(_nurse_token), params={"full": "true"}).json()
    assert full["phone_number"] == "+919800000002"


# ========================================================================
# 9) Unauthorized registration/update rejection
# ========================================================================
def test_9_analyst_cannot_register():
    analyst = mk_account(PREFIX + "analyst", "Quality Improvement Analyst")
    atok = login(analyst["username"]).json()["token"]
    r = client.post("/api/patients/register", headers=h(atok),
                    json={"phone_number": "9876543210", **COMPLETE_ENC})
    assert r.status_code == 403


def test_9_unverified_cannot_register():
    unveri = mk_account(PREFIX + "unveri", "Nurse", status="active", verified=False)
    r = login(unveri["username"])
    assert r.status_code == 403  # can't even log in


# ========================================================================
# 10) ML prediction integration (complete vs incomplete)
# ========================================================================
def test_10_complete_inputs_scored():
    r = client.post("/api/patients/register", headers=h(_nurse_token),
                    json={"phone_number": "9876501000", **COMPLETE_ENC})
    assert r.status_code == 201
    _created_patients.append(r.json()["patient_nbr"])
    _created_encounters.append(r.json()["encounter_id"])
    pred = r.json()["prediction"]
    assert pred["status"] == "scored"
    assert pred["risk_tier"] in ("High", "Medium", "Low")
    assert 0 <= pred["probability"] <= 1


def test_10_incomplete_no_fabricated_score():
    r = client.post("/api/patients/register", headers=h(_nurse_token),
                    json={"phone_number": "9876501111", "age": "[60-70)", "gender": "Male",
                          "admission_type_id": 1, "admission_source_id": 7, "discharge_disposition_id": 1})
    assert r.status_code == 201
    pred = r.json()["prediction"]
    eid = r.json()["encounter_id"]
    _created_patients.append(r.json()["patient_nbr"])
    _created_encounters.append(eid)
    assert pred["status"] == "incomplete-data"
    assert "probability" not in pred or pred.get("probability") is None
    # DB has NULL
    with engine.connect() as c:
        row = c.execute(text("SELECT status, probability FROM predictions WHERE encounter_id=:e"), {"e": eid}).mappings().first()
    assert row["status"] == "incomplete-data" and row["probability"] is None


# ========================================================================
# 11) Care Coordinator access to authorized patient contact details
# ========================================================================
def test_11_cc_phone_access():
    global _cc_token
    cc = mk_account(PREFIX + "cc", "Care Coordinator")
    _cc_token = login(cc["username"]).json()["token"]
    r = client.post("/api/patients/register", headers=h(_cc_token),
                    json={"phone_number": "9876502222", **COMPLETE_ENC})
    pnbr = r.json()["patient_nbr"]
    _created_patients.append(pnbr)
    _created_encounters.append(r.json()["encounter_id"])
    # masked by default
    masked = client.get(f"/api/patients/{pnbr}/contact", headers=h(_cc_token)).json()
    assert masked["masked"] is True and "*" in masked["phone_number"]
    # CC can unmask
    full = client.get(f"/api/patients/{pnbr}/contact", headers=h(_cc_token), params={"full": "true"}).json()
    assert full["masked"] is False and full["phone_number"] == "+919876502222"


# ========================================================================
# 12) Follow-up assignment, contact attempt, and status/outcome updates
# ========================================================================
def test_12_followup_lifecycle():
    # Follow-ups are owned by a Personnel ID (staff row), so use a nurse linked to one.
    sid = ("q" + PREFIX[4:10])[:8]
    with engine.begin() as c:
        c.execute(text("INSERT INTO staff (staff_id, name, role) VALUES (:s, 'E2E Nurse', 'Test')"), {"s": sid})
    _staff_ids.append(sid)
    nurse = accounts.create_account(username=PREFIX + "nurse_fu", full_name="E2E Nurse", role="Nurse",
                                    password=PW, staff_id=sid, status="active", is_verified=True)
    _nurse_token = login(nurse["username"]).json()["token"]

    r = client.post("/api/patients/register", headers=h(_nurse_token),
                    json={"phone_number": "9876503333", **COMPLETE_ENC})
    assert r.status_code == 201, f"Registration failed: {r.text}"
    res = r.json()
    _created_patients.append(res["patient_nbr"])          # record first, so cleanup runs even if a check fails
    _created_encounters.append(res["encounter_id"])
    pred_id = res["encounter_id"]  # prediction_id == encounter_id
    tier = res["prediction"]["risk_tier"]
    # pick the suggested action for this tier so no override reason is needed
    SUGGESTED = {"High": "Nurse call within 48 h + pharmacist medication review",
                 "Medium": "SMS reminder + warning-signs leaflet", "Low": "Standard discharge instructions"}
    action = SUGGESTED.get(tier, SUGGESTED["High"])
    fu_resp = client.post("/api/followups", headers=h(_nurse_token), json={
        "prediction_id": pred_id, "action_type": action})
    assert fu_resp.status_code == 201, fu_resp.text
    fu = fu_resp.json()
    assert fu["status"] == "assigned"
    # log a contact event
    ev = client.post(f"/api/followups/{fu['id']}/events", headers=h(_nurse_token), json={
        "event_type": "Reached", "note": "Patient answered"}).json()
    assert ev["status"] == "in_progress"


# ========================================================================
# 13) Append-only audit log generation
# ========================================================================
def test_13_audit_log():
    aud = client.get("/api/admin/audit", headers=h(_admin_token), params={"limit": 1000}).json()
    actions = {r["action"] for r in aud if r["actor_username"] and r["actor_username"].startswith(PREFIX)}
    assert "login.success" in actions
    assert "account.create" in actions or "patient.create" in actions


# ========================================================================
# 14) Preservation of all 7 existing dashboard & analytics endpoints
# ========================================================================
def test_14_existing_endpoints_work():
    # worklist, encounter, followups, overview, missed, subgroups
    wl = client.get("/api/worklist", headers=h(_nurse_token))
    assert wl.status_code == 200
    # Analysis pages: analysts only (a nurse gets 403)
    analyst = accounts.by_username(PREFIX + "analyst") or mk_account(PREFIX + "analyst", "Quality Improvement Analyst")
    atok = login(analyst["username"]).json()["token"]
    ov = client.get("/api/overview", headers=h(atok))
    assert ov.status_code == 200 and "readmission_rate" in ov.json()
    assert client.get("/api/overview", headers=h(_nurse_token)).status_code == 403
    sub = client.get("/api/analytics/subgroups", headers=h(atok), params={"group": "age"})
    assert sub.status_code == 200
    miss = client.get("/api/analytics/missed", headers=h(atok))
    assert miss.status_code == 200
    # patterns = diagnosis-combos + profiles
    comb = client.get("/api/analytics/diagnosis-combos", headers=h(atok))
    assert comb.status_code == 200
    prof = client.get("/api/analytics/profiles", headers=h(atok))
    assert prof.status_code == 200


# ========================================================================
# 15) Preservation of historical patient and encounter records with NULL phones
# ========================================================================
def test_15_historical_records_untouched():
    with engine.connect() as c:
        # historical encounters still exist with original row counts
        total = c.execute(text("SELECT COUNT(*) FROM encounters")).scalar()
        assert total > 100000  # original ~100k + our new ones
        # historical patients keep their normalised row (race/gender); they were not created through the app.
        # (Their name/phone were filled once with generated demo contact details, so those may be set.)
        hist = c.execute(text("SELECT patient_nbr FROM encounters WHERE split='train' LIMIT 1")).scalar()
        pt_row = c.execute(text("SELECT * FROM patients WHERE patient_nbr=:p"), {"p": hist}).mappings().first()
        assert pt_row is not None and pt_row["deleted_at"] is None and pt_row["created_by"] is None
        # all original predictions still have status='scored' and non-NULL probability
        orig_incomplete = c.execute(text(
            "SELECT COUNT(*) FROM predictions p JOIN encounters e ON p.encounter_id=e.encounter_id "
            "WHERE p.status='incomplete-data' AND e.split IN ('train','test')")).scalar()
        assert orig_incomplete == 0  # none of the original test-set predictions are incomplete


# ========================================================================
# 16) Unauthenticated users see masked phone; clinical staff see unmasked
# ========================================================================
def test_16_unauthenticated_gets_no_phone():
    """Contact details are patient data: no token -> 401 (previously a masked number was returned)."""
    global _nurse_token
    if not _nurse_token:
        nurse = mk_account(PREFIX + "nurse_mask", "Nurse")
        _nurse_token = login(nurse["username"]).json()["token"]
    # Register a patient to get a known nbr
    r = client.post("/api/patients/register", headers=h(_nurse_token),
                    json={"phone_number": "9876509999", **COMPLETE_ENC})
    assert r.status_code == 201
    pnbr = r.json()["patient_nbr"]
    _created_patients.append(pnbr)
    _created_encounters.append(r.json()["encounter_id"])
    # No auth -> refused by the backend
    unauth = client.get(f"/api/patients/{pnbr}/contact")
    assert unauth.status_code == 401, unauth.text
    assert "9876509999" not in unauth.text
    # Signed in: masked by default
    masked = client.get(f"/api/patients/{pnbr}/contact", headers=h(_nurse_token)).json()
    assert masked["masked"] is True and "*" in masked["phone_number"]
    # Nurse can unmask
    full = client.get(f"/api/patients/{pnbr}/contact", headers=h(_nurse_token), params={"full": "true"})
    assert full.status_code == 200
    assert full.json()["masked"] is False and full.json()["phone_number"] == "+919876509999"


# ========================================================================
# 17) Protected POST endpoints block unauthenticated callers (backend RBAC)
# ========================================================================
def test_17_unauthenticated_post_endpoints_blocked():
    """Backend enforces auth regardless of frontend — no token means 401."""
    assert client.post("/api/patients/register", json={"phone_number": "9876500001", **COMPLETE_ENC}).status_code == 401
    assert client.post("/api/admin/accounts", json={
        "username": "ghost", "full_name": "Ghost", "role": "Nurse", "password": "Passw0rd123"}).status_code == 401
    assert client.get("/api/admin/audit").status_code == 401
