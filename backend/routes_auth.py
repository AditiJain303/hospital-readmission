"""Authentication + admin (personnel management, audit viewer) routes."""
import re
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, model_validator
from sqlalchemy import text

from . import accounts, audit
from .accounts import AuthError
from .auth_db import ACCOUNT_STATUSES, CLINICAL_ROLES, ROLES
from .db import engine
from .deps import client_ip, current_account, require_admin, token_from_header

router = APIRouter()


def _iso(v):
    return v.isoformat() + "Z" if v is not None else None   # stored as naive UTC


def public_account(acct: dict) -> dict:
    """Account shape safe to return. Never includes password_hash or session tokens."""
    return {
        "account_id": acct["account_id"], "staff_id": acct.get("staff_id"),
        "personnel_id": acct.get("staff_id") or acct["username"],
        "username": acct["username"], "email": acct.get("email"),
        "full_name": acct["full_name"], "role": acct["role"],
        "status": acct["status"], "is_verified": bool(acct["is_verified"]),
        "last_login_at": _iso(acct.get("last_login_at")),
        "locked_until": _iso(acct.get("locked_until")),
        "created_at": _iso(acct.get("created_at")),
    }


def personnel_view(r: dict) -> dict:
    out = public_account(r)
    out.update({
        "job_title": r.get("job_title"), "staff_name": r.get("staff_name"),
        "password_changed_at": _iso(r.get("password_changed_at")),
        "failed_attempts": int(r.get("failed_attempts") or 0),
        "assignments": {"total": int(r.get("followups_total") or 0),
                        "open": int(r.get("followups_open") or 0),
                        "done": int(r.get("followups_done") or 0)},
    })
    return out


# --------------------------------------------------------------- schemas -----
class LoginIn(BaseModel):
    username: Optional[str] = None
    personnel_id: Optional[str] = None
    password: str

    @model_validator(mode="after")
    def _one_id(self):
        if not (self.username or self.personnel_id):
            raise ValueError("username")
        return self


class AccountIn(BaseModel):
    username: str
    full_name: str
    role: str
    password: str
    email: Optional[str] = None
    staff_id: Optional[str] = None
    new_staff_job_title: Optional[str] = None   # create a new Personnel ID (staff row) for this person
    status: str = "pending"
    is_verified: bool = False


class AccountPatch(BaseModel):
    full_name: Optional[str] = None
    email: Optional[str] = None
    role: Optional[str] = None
    status: Optional[str] = None
    is_verified: Optional[bool] = None
    staff_id: Optional[str] = None


class PasswordIn(BaseModel):
    password: str


class PasswordChangeIn(BaseModel):
    current_password: str
    new_password: str


def _err(e: AuthError):
    return HTTPException(e.status, e.message)


# ------------------------------------------------------------- auth routes ---
@router.post("/api/auth/login")
def login(body: LoginIn, request: Request):
    try:
        acct, token = accounts.login(
            body.personnel_id or body.username, body.password,
            ip=client_ip(request), user_agent=request.headers.get("user-agent"))
    except AuthError as e:
        raise _err(e)
    return {"token": token, "account": public_account(acct)}


@router.post("/api/auth/logout")
def logout(request: Request, acct=Depends(current_account)):
    accounts.logout(token_from_header(request.headers.get("authorization")), actor=acct, ip=client_ip(request))
    return {"ok": True}


@router.get("/api/auth/me")
def me(acct=Depends(current_account)):
    """Session validation: 200 with the account while the session is valid, 401 otherwise."""
    return public_account(acct)


@router.post("/api/auth/password")
def change_password(body: PasswordChangeIn, request: Request, acct=Depends(current_account)):
    try:
        accounts.change_own_password(acct, body.current_password, body.new_password,
                                     token=token_from_header(request.headers.get("authorization")),
                                     ip=client_ip(request))
    except AuthError as e:
        raise _err(e)
    return {"ok": True}


# ---------------------------------------------------------- admin: accounts --
@router.get("/api/admin/accounts")
def admin_list_accounts(_admin=Depends(require_admin)):
    return [personnel_view(a) for a in accounts.list_personnel()]


@router.get("/api/admin/personnel")
def admin_personnel(_admin=Depends(require_admin)):
    """Personnel, roles and follow-up assignments (no credentials of any kind)."""
    with engine.connect() as c:
        by_status = {r[0]: int(r[1]) for r in c.execute(text(
            "SELECT f.status, COUNT(*) FROM followups f JOIN encounters e ON e.encounter_id = f.encounter_id "
            "WHERE e.deleted_at IS NULL GROUP BY f.status"))}
        unassigned = int(c.execute(text(
            "SELECT COUNT(*) FROM followups f JOIN encounters e ON e.encounter_id = f.encounter_id "
            "WHERE e.deleted_at IS NULL AND (f.assigned_to IS NULL OR f.assigned_to NOT IN "
            "(SELECT staff_id FROM staff_accounts WHERE staff_id IS NOT NULL))")).scalar())
    return {"accounts": [personnel_view(a) for a in accounts.list_personnel()],
            "unlinked_staff": accounts.unlinked_staff(),
            "followups_by_status": by_status, "followups_without_account": unassigned,
            "roles": list(ROLES)}


def _new_staff_id(c):
    nums = [int(r[0][1:]) for r in c.execute(text("SELECT staff_id FROM staff"))
            if re.fullmatch(r"s\d+", r[0] or "")]
    return f"s{(max(nums) + 1 if nums else 1):02d}"


@router.post("/api/admin/accounts", status_code=201)
def admin_create_account(body: AccountIn, request: Request, admin=Depends(require_admin)):
    staff_id = body.staff_id or None
    if body.new_staff_job_title and not staff_id:
        if body.role not in CLINICAL_ROLES:
            raise HTTPException(400, "Only clinical roles need a Personnel ID for follow-up assignments.")
        with engine.begin() as c:
            staff_id = _new_staff_id(c)
            c.execute(text("INSERT INTO staff (staff_id, name, role) VALUES (:s, :n, :r)"),
                      {"s": staff_id, "n": body.full_name.strip()[:64], "r": body.new_staff_job_title.strip()[:64]})
    try:
        acct = accounts.create_account(
            username=body.username.strip(), full_name=body.full_name.strip(), role=body.role,
            password=body.password, email=body.email, staff_id=staff_id,
            status=body.status, is_verified=body.is_verified, created_by=admin["account_id"])
    except AuthError as e:
        raise _err(e)
    audit.record(audit.ACCOUNT_CREATE, actor=admin, target_type="account",
                 target_id=acct["account_id"],
                 detail={"username": acct["username"], "role": acct["role"], "staff_id": staff_id},
                 ip=client_ip(request))
    return public_account(acct)


@router.patch("/api/admin/accounts/{account_id}")
def admin_update_account(account_id: int, body: AccountPatch, request: Request, admin=Depends(require_admin)):
    changes = body.model_dump(exclude_unset=True)
    if account_id == admin["account_id"] and (
            changes.get("status") not in (None, "active") or changes.get("role") not in (None, "Administrator")
            or changes.get("is_verified") is False):
        raise HTTPException(400, "You cannot remove your own administrator access.")
    try:
        acct = accounts.update_account(account_id, actor=admin, ip=client_ip(request), **changes)
    except AuthError as e:
        raise _err(e)
    return public_account(acct)


@router.post("/api/admin/accounts/{account_id}/password")
def admin_set_password(account_id: int, body: PasswordIn, request: Request, admin=Depends(require_admin)):
    """Set a new password for someone (e.g. they forgot it). The admin never sees the old one."""
    if not accounts.by_id(account_id):
        raise HTTPException(404, "Account not found.")
    try:
        accounts.set_password(account_id, body.password, actor=admin, ip=client_ip(request))
    except AuthError as e:
        raise _err(e)
    return {"ok": True}


# ------------------------------------------------------------ admin: audit ---
@router.get("/api/admin/audit")
def admin_audit(action: Optional[str] = None, actor: Optional[str] = None,
                limit: int = Query(100, ge=1, le=1000), _admin=Depends(require_admin)):
    where, params = ["1=1"], {}
    if action:
        where.append("action = :action")
        params["action"] = action
    if actor:
        where.append("actor_username = :actor")
        params["actor"] = actor
    params["lim"] = limit
    with engine.connect() as c:
        rows = c.execute(text(
            f"SELECT audit_id, at, actor_account_id, actor_username, actor_role, action, "
            f"target_type, target_id, detail, ip FROM audit_log WHERE {' AND '.join(where)} "
            f"ORDER BY audit_id DESC LIMIT :lim"), params).mappings()
        out = []
        for r in rows:
            d = dict(r)
            d["at"] = d["at"].isoformat() if d["at"] else None
            out.append(d)
    return out


@router.get("/api/admin/audit-actions")
def admin_audit_actions(_admin=Depends(require_admin)):
    return audit.ALL_ACTIONS
