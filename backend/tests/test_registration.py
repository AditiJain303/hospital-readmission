"""Milestone B tests: patient registration, ML integration, phone validation/masking.

Creates throwaway accounts + patients/encounters and cleans them up, so it
never disturbs historical records.
Run:  python -m pytest backend/tests/test_registration.py -q
"""
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import bindparam, text

from backend import phones
from backend.accounts import create_account
from backend.db import engine
from backend.main import app

client = TestClient(app)
PREFIX = f"rt_{uuid.uuid4().hex[:8]}_"
PW = "Str0ngPass99"
_created_patients = []
_created_encounters = []


def mk(role):
    uname = f"{PREFIX}{role.replace(' ', '').lower()}{uuid.uuid4().hex[:4]}"
    return create_account(username=uname, full_name=f"T {role}", role=role,
                          password=PW, status="active", is_verified=True)


def token(role):
    a = mk(role)
    return client.post("/api/auth/login", json={"username": a["username"], "password": PW}).json()["token"]


def h(tok):
    return {"Authorization": f"Bearer {tok}"}


COMPLETE = dict(age="[70-80)", gender="Female", race="Caucasian",
                admission_type_id=1, admission_source_id=7, discharge_disposition_id=3,
                time_in_hospital=6, num_lab_procedures=40, num_procedures=1,
                num_medications=18, number_outpatient=0, number_emergency=1,
                number_inpatient=2, number_diagnoses=9, diag_1="428", diag_2="250", diag_3="401",
                medications={"insulin": "Up", "metformin": "Steady"})


@pytest.fixture(scope="module", autouse=True)
def cleanup():
    yield
    exp = bindparam("i", expanding=True)
    with engine.begin() as c:
        if _created_encounters:
            c.execute(text("DELETE FROM predictions WHERE encounter_id IN :i").bindparams(exp), {"i": _created_encounters})
            c.execute(text("DELETE FROM encounters WHERE encounter_id IN :i").bindparams(exp), {"i": _created_encounters})
        if _created_patients:
            c.execute(text("DELETE FROM patients WHERE patient_nbr IN :i").bindparams(exp), {"i": _created_patients})
        c.execute(text("DELETE FROM sessions WHERE account_id IN (SELECT account_id FROM staff_accounts WHERE username LIKE :p)"), {"p": PREFIX + "%"})
        c.execute(text("DELETE FROM staff_accounts WHERE username LIKE :p"), {"p": PREFIX + "%"})
        c.execute(text("DELETE FROM audit_log WHERE actor_username LIKE :p"), {"p": PREFIX + "%"})


def _register(tok, body):
    r = client.post("/api/patients/register", headers=h(tok), json=body)
    if r.status_code == 201:
        res = r.json()
        _created_encounters.append(res["encounter_id"])
        _created_patients.append(res["patient_nbr"])
    return r


# ---- phone unit tests ----
def test_phone_india_and_intl():
    assert phones.normalise("9876543210") == "+919876543210"
    assert phones.normalise("+1 415 555 0132") == "+14155550132"
    with pytest.raises(phones.PhoneError):
        phones.normalise("12345")


def test_phone_mask():
    assert phones.mask("+919876543210").endswith("10")
    assert "*" in phones.mask("+919876543210")


# ---- registration: complete -> scored ----
def test_register_complete_scores():
    tok = token("Nurse")
    r = _register(tok, {"phone_number": "9876543210", "full_name": "Reg Test", **COMPLETE})
    assert r.status_code == 201, r.text
    pred = r.json()["prediction"]
    assert pred["status"] == "scored"
    assert pred["risk_tier"] in ("High", "Medium", "Low")
    assert 0.0 <= pred["probability"] <= 1.0


# ---- registration: incomplete -> no fabricated score ----
def test_register_incomplete_no_score():
    tok = token("Care Coordinator")
    # admission codes are required by the schema; clinical model inputs + medications are missing
    body = {"phone_number": "9876501234", "age": "[60-70)", "gender": "Male",
            "admission_type_id": 1, "admission_source_id": 7, "discharge_disposition_id": 1}
    r = _register(tok, body)
    assert r.status_code == 201, r.text
    pred = r.json()["prediction"]
    assert pred["status"] == "incomplete-data"
    assert "probability" not in pred
    assert set(pred["missing_fields"])  # non-empty
    # DB row stores NULL score
    eid = r.json()["encounter_id"]
    with engine.connect() as c:
        row = c.execute(text("SELECT status, probability, risk_tier FROM predictions WHERE encounter_id=:e"), {"e": eid}).mappings().first()
    assert row["status"] == "incomplete-data" and row["probability"] is None and row["risk_tier"] is None


# ---- bad phone rejected ----
def test_register_bad_phone_rejected():
    tok = token("Nurse")
    r = client.post("/api/patients/register", headers=h(tok), json={"phone_number": "123", **COMPLETE})
    assert r.status_code == 422


# ---- new patient requires phone ----
def test_register_new_patient_requires_phone():
    tok = token("Nurse")
    r = client.post("/api/patients/register", headers=h(tok), json={**COMPLETE})
    assert r.status_code == 422


# ---- duplicate prevention ----
def test_duplicate_encounter_rejected():
    tok = token("Nurse")
    r1 = _register(tok, {"phone_number": "9811112222", **COMPLETE})
    assert r1.status_code == 201
    pnbr = r1.json()["patient_nbr"]
    r2 = client.post("/api/patients/register", headers=h(tok), json={"patient_nbr": pnbr, **COMPLETE})
    assert r2.status_code == 409, r2.text


# ---- RBAC: analyst cannot register ----
def test_analyst_cannot_register():
    tok = token("Quality Improvement Analyst")
    r = client.post("/api/patients/register", headers=h(tok), json={"phone_number": "9876543210", **COMPLETE})
    assert r.status_code == 403


# ---- phone masking + unmask access + audit ----
def test_phone_masking_and_unmask():
    nurse = token("Nurse")
    r = _register(nurse, {"phone_number": "9876540000", **COMPLETE})
    pnbr = r.json()["patient_nbr"]
    # masked by default
    m = client.get(f"/api/patients/{pnbr}/contact", headers=h(nurse)).json()
    assert m["masked"] is True and "*" in m["phone_number"]
    # nurse can unmask
    full = client.get(f"/api/patients/{pnbr}/contact", headers=h(nurse), params={"full": "true"}).json()
    assert full["masked"] is False and full["phone_number"] == "+919876540000"
    # analysts get no contact details at all (names and phones are clinical-only)
    analyst = token("Quality Improvement Analyst")
    assert client.get(f"/api/patients/{pnbr}/contact", headers=h(analyst), params={"full": "true"}).status_code == 403


# ---- phone update ----
def test_phone_update():
    nurse = token("Nurse")
    r = _register(nurse, {"phone_number": "9876549999", **COMPLETE})
    pnbr = r.json()["patient_nbr"]
    up = client.patch(f"/api/patients/{pnbr}/contact", headers=h(nurse), json={"phone_number": "9812345678"})
    assert up.status_code == 200
    full = client.get(f"/api/patients/{pnbr}/contact", headers=h(nurse), params={"full": "true"}).json()
    assert full["phone_number"] == "+919812345678"


# ---- unauthenticated blocked ----
def test_register_requires_auth():
    assert client.post("/api/patients/register", json={"phone_number": "9876543210", **COMPLETE}).status_code == 401
