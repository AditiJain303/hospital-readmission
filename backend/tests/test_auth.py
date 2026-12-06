"""Milestone A tests: auth, RBAC, lockout, audit, account lifecycle.

Uses a real DB (the same one the app uses). Creates throwaway accounts with a
unique prefix and cleans them up, so it never touches existing data.
Run:  python -m pytest backend/tests/test_auth.py -q
"""
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from backend import security
from backend.accounts import create_account
from backend.db import engine
from backend.main import app

client = TestClient(app)
PREFIX = f"t_{uuid.uuid4().hex[:8]}_"
PW = "Str0ngPass99"


_seq = [0]


def mk(role, status="active", verified=True, pw=PW):
    _seq[0] += 1
    uname = f"{PREFIX}{role.replace(' ', '').lower()}{_seq[0]}"
    acct = create_account(username=uname,
                          full_name=f"Test {role}", role=role, password=pw,
                          status=status, is_verified=verified)
    return acct


@pytest.fixture(scope="module", autouse=True)
def cleanup():
    yield
    with engine.begin() as c:
        ids = [r[0] for r in c.execute(text(
            "SELECT account_id FROM staff_accounts WHERE username LIKE :p"), {"p": PREFIX + "%"})]
        if ids:
            c.execute(text("DELETE FROM sessions WHERE account_id IN :i").bindparams(
                __import__("sqlalchemy").bindparam("i", expanding=True)), {"i": ids})
            c.execute(text("DELETE FROM staff_accounts WHERE username LIKE :p"), {"p": PREFIX + "%"})
        c.execute(text("DELETE FROM audit_log WHERE actor_username LIKE :p"), {"p": PREFIX + "%"})


def login(username, password):
    return client.post("/api/auth/login", json={"username": username, "password": password})


def test_login_success_and_me():
    a = mk("Nurse")
    r = login(a["username"], PW)
    assert r.status_code == 200, r.text
    tok = r.json()["token"]
    assert r.json()["account"]["role"] == "Nurse"
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {tok}"})
    assert me.status_code == 200 and me.json()["username"] == a["username"]
    assert "password_hash" not in me.json()


def test_wrong_password_rejected():
    a = mk("Care Coordinator")
    assert login(a["username"], "wrong-password-1").status_code == 401


def test_unverified_blocked():
    a = mk("Nurse", status="active", verified=False)
    r = login(a["username"], PW)
    assert r.status_code == 403 and "certified" in r.json()["detail"].lower()


def test_suspended_blocked():
    a = mk("Nurse", status="suspended", verified=True)
    assert login(a["username"], PW).status_code == 403


def test_logout_invalidates_token():
    a = mk("Care Coordinator")
    tok = login(a["username"], PW).json()["token"]
    h = {"Authorization": f"Bearer {tok}"}
    assert client.post("/api/auth/logout", headers=h).status_code == 200
    assert client.get("/api/auth/me", headers=h).status_code == 401


def test_lockout_after_failures():
    a = mk("Nurse")
    security.reset_rate(f"{a['username']}|testclient")
    for _ in range(security.MAX_FAILED):
        login(a["username"], "nope-nope-1")
    # even the correct password is now refused with 423 (locked)
    r = login(a["username"], PW)
    assert r.status_code == 423, r.text


def test_rbac_admin_only():
    nurse = mk("Nurse")
    admin = mk("Administrator")
    ntok = login(nurse["username"], PW).json()["token"]
    atok = login(admin["username"], PW).json()["token"]
    assert client.get("/api/admin/accounts", headers={"Authorization": f"Bearer {ntok}"}).status_code == 403
    assert client.get("/api/admin/accounts", headers={"Authorization": f"Bearer {atok}"}).status_code == 200
    assert client.get("/api/admin/accounts").status_code == 401  # no token


def test_admin_account_lifecycle_and_audit():
    admin = mk("Administrator")
    atok = login(admin["username"], PW).json()["token"]
    h = {"Authorization": f"Bearer {atok}"}
    # create a pending account
    r = client.post("/api/admin/accounts", headers=h, json={
        "username": PREFIX + "newnurse", "full_name": "New Nurse", "role": "Nurse",
        "password": PW, "status": "pending", "is_verified": False})
    assert r.status_code == 201, r.text
    aid = r.json()["account_id"]
    # pending+unverified cannot log in
    assert login(PREFIX + "newnurse", PW).status_code == 403
    # admin verifies + activates
    r = client.patch(f"/api/admin/accounts/{aid}", headers=h, json={"is_verified": True, "status": "active"})
    assert r.status_code == 200 and r.json()["is_verified"] is True
    # now login works
    assert login(PREFIX + "newnurse", PW).status_code == 200
    # audit log has the create + verify
    aud = client.get("/api/admin/audit", headers=h, params={"limit": 1000}).json()
    actions = {row["action"] for row in aud}
    assert "account.create" in actions and "login.success" in actions


def test_duplicate_username_rejected():
    admin = mk("Administrator")
    atok = login(admin["username"], PW).json()["token"]
    h = {"Authorization": f"Bearer {atok}"}
    body = {"username": PREFIX + "dup", "full_name": "Dup", "role": "Nurse", "password": PW}
    assert client.post("/api/admin/accounts", headers=h, json=body).status_code == 201
    assert client.post("/api/admin/accounts", headers=h, json=body).status_code == 409


def test_weak_password_rejected():
    admin = mk("Administrator")
    atok = login(admin["username"], PW).json()["token"]
    h = {"Authorization": f"Bearer {atok}"}
    r = client.post("/api/admin/accounts", headers=h, json={
        "username": PREFIX + "weak", "full_name": "Weak", "role": "Nurse", "password": "short"})
    assert r.status_code == 400
