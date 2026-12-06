"""Account + session data access and the login state machine (Milestone A).

Separates DB work from the HTTP layer (routes_auth.py). All timestamps are
timezone-aware UTC (see security.now()).
"""
from datetime import timedelta

from sqlalchemy import text

from . import audit, security
from .auth_db import ACCOUNT_STATUSES, ROLES
from .db import engine


class AuthError(Exception):
    """Login/authorisation failure with an HTTP status and safe message."""
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# ------------------------------------------------------------- data access ---
def _row(sql, **p):
    with engine.connect() as c:
        r = c.execute(text(sql), p).mappings().first()
    return dict(r) if r else None


# A person's name is stored once. For an account linked to a Personnel ID it lives in staff.name
# (the same record follow-up assignment uses) and staff_accounts.full_name is NULL; accounts
# without a Personnel ID (e.g. admin, analyst) keep their name in staff_accounts.full_name.
ACCOUNT_SQL = ("SELECT a.*, s.name AS staff_person_name FROM staff_accounts a "
               "LEFT JOIN staff s ON s.staff_id = a.staff_id")
STAFF_NAME_MAX = 64     # staff.name


def _account_row(where, **p):
    r = _row(f"{ACCOUNT_SQL} WHERE {where}", **p)
    if r:
        name = r.pop("staff_person_name")
        if r.get("staff_id") and name is not None:
            r["full_name"] = name
    return r


def by_username(username):
    return _account_row("a.username = :u", u=username)


def by_id(account_id):
    return _account_row("a.account_id = :i", i=account_id)


def by_staff_id(staff_id):
    return _account_row("a.staff_id = :s", s=staff_id)


def by_login_id(login_id):
    """Sign-in identifier: the Personnel ID (staff_id, e.g. s01) or the username.
    An exact username match wins so the lookup is never ambiguous."""
    login_id = (login_id or "").strip()
    if not login_id:
        return None
    return by_username(login_id) or by_staff_id(login_id)


def _check_staff_link(staff_id, account_id=None):
    if staff_id in (None, ""):
        return None
    with engine.connect() as c:
        if not c.execute(text("SELECT 1 FROM staff WHERE staff_id = :s"), {"s": staff_id}).first():
            raise AuthError(400, f"Personnel ID {staff_id} does not exist in the staff list.")
    other = by_staff_id(staff_id)
    if other and other["account_id"] != account_id:
        raise AuthError(409, f"Personnel ID {staff_id} is already linked to another account.")
    return staff_id


# Never include password_hash here: this feeds the admin personnel view.
PERSONNEL_SQL = """
SELECT a.account_id, a.staff_id, a.username, a.email, COALESCE(s.name, a.full_name) AS full_name, a.role, a.status,
       a.is_verified, a.failed_attempts, a.locked_until, a.last_login_at, a.created_at,
       a.password_changed_at, s.name AS staff_name, s.role AS job_title,
       COALESCE(fu.total, 0) AS followups_total, COALESCE(fu.open_n, 0) AS followups_open,
       COALESCE(fu.done_n, 0) AS followups_done
FROM staff_accounts a
LEFT JOIN staff s ON s.staff_id = a.staff_id
LEFT JOIN (
    SELECT f.assigned_to, COUNT(*) AS total,
           SUM(f.status <> 'done') AS open_n, SUM(f.status = 'done') AS done_n
    FROM followups f JOIN encounters e ON e.encounter_id = f.encounter_id
    WHERE e.deleted_at IS NULL GROUP BY f.assigned_to
) fu ON fu.assigned_to = a.staff_id
ORDER BY a.account_id
"""


def list_personnel():
    with engine.connect() as c:
        return [dict(r) for r in c.execute(text(PERSONNEL_SQL)).mappings()]


def unlinked_staff():
    """Staff (follow-up assignees) that have no sign-in account yet."""
    with engine.connect() as c:
        return [dict(r) for r in c.execute(text(
            "SELECT s.staff_id, s.name, s.role FROM staff s LEFT JOIN staff_accounts a "
            "ON a.staff_id = s.staff_id WHERE a.account_id IS NULL ORDER BY s.staff_id")).mappings()]


def list_accounts():
    with engine.connect() as c:
        return [dict(r) for r in c.execute(text(
            "SELECT a.account_id, a.staff_id, a.username, a.email, COALESCE(s.name, a.full_name) AS full_name, "
            "a.role, a.status, a.is_verified, a.failed_attempts, a.locked_until, a.last_login_at, a.created_at "
            "FROM staff_accounts a LEFT JOIN staff s ON s.staff_id = a.staff_id ORDER BY a.account_id")).mappings()]


def create_account(*, username, full_name, role, password, email=None,
                   staff_id=None, status="pending", is_verified=False,
                   created_by=None):
    if role not in ROLES:
        raise AuthError(400, f"Role must be one of: {', '.join(ROLES)}")
    if status not in ACCOUNT_STATUSES:
        raise AuthError(400, f"Status must be one of: {', '.join(ACCOUNT_STATUSES)}")
    problem = security.password_problem(password)
    if problem:
        raise AuthError(400, problem)
    if by_username(username) or by_staff_id(username):
        raise AuthError(409, "That username is already taken.")
    staff_id = _check_staff_link(staff_id)
    full_name = (full_name or "").strip()
    if not full_name:
        raise AuthError(400, "Enter the person's full name.")
    if staff_id and len(full_name) > STAFF_NAME_MAX:
        raise AuthError(400, f"Full name must be at most {STAFF_NAME_MAX} characters.")
    ts = security.now()
    params = {
        "staff_id": staff_id, "username": username, "email": email,
        "full_name": None if staff_id else full_name, "role": role,
        "password_hash": security.hash_password(password),
        "status": status, "is_verified": is_verified,
        "failed_attempts": 0, "locked_until": None, "last_login_at": None,
        "created_at": ts, "created_by": created_by, "updated_at": ts, "password_changed_at": ts,
    }
    with engine.begin() as c:
        if staff_id:    # the name given for this person is the one stored on their staff record
            c.execute(text("UPDATE staff SET name = :n WHERE staff_id = :s"), {"n": full_name, "s": staff_id})
        res = c.execute(text(
            "INSERT INTO staff_accounts (staff_id, username, email, full_name, role, "
            "password_hash, status, is_verified, failed_attempts, locked_until, "
            "last_login_at, created_at, created_by, updated_at, password_changed_at) VALUES "
            "(:staff_id, :username, :email, :full_name, :role, :password_hash, :status, "
            ":is_verified, :failed_attempts, :locked_until, :last_login_at, :created_at, "
            ":created_by, :updated_at, :password_changed_at)"), params)
        account_id = res.lastrowid
    return by_id(account_id)


def update_account(account_id, *, actor=None, ip=None, **changes):
    """Update a limited set of fields. Logs account.update / status / verify."""
    allowed = {"full_name", "email", "role", "status", "is_verified", "staff_id"}
    bad = set(changes) - allowed
    if bad:
        raise AuthError(400, f"Cannot update: {', '.join(sorted(bad))}")
    acct = by_id(account_id)
    if not acct:
        raise AuthError(404, "Account not found.")
    if "role" in changes and changes["role"] not in ROLES:
        raise AuthError(400, f"Role must be one of: {', '.join(ROLES)}")
    if "status" in changes and changes["status"] not in ACCOUNT_STATUSES:
        raise AuthError(400, f"Status must be one of: {', '.join(ACCOUNT_STATUSES)}")
    if "staff_id" in changes:
        changes["staff_id"] = _check_staff_link(changes["staff_id"], account_id)
    if not changes:
        return acct
    requested = set(changes)
    # Where the name is stored (see ACCOUNT_SQL): on the staff record when linked, else on the account.
    new_staff = changes.get("staff_id", acct["staff_id"])
    staff_name = None
    if "full_name" in changes:
        name = (changes["full_name"] or "").strip()
        if not name:
            raise AuthError(400, "Enter the person's full name.")
        if new_staff and len(name) > STAFF_NAME_MAX:
            raise AuthError(400, f"Full name must be at most {STAFF_NAME_MAX} characters.")
        changes["full_name"] = name
    if new_staff:
        staff_name = changes.get("full_name")       # rename the person, if asked
        changes["full_name"] = None
    elif acct["staff_id"] and "full_name" not in changes:
        changes["full_name"] = acct["full_name"]     # unlinking: the account keeps the person's name
    changes["updated_at"] = security.now()
    sets = ", ".join(f"{k} = :{k}" for k in changes)
    with engine.begin() as c:
        if staff_name:
            c.execute(text("UPDATE staff SET name = :n WHERE staff_id = :s"), {"n": staff_name, "s": new_staff})
        # revoke sessions when an account is suspended/deactivated
        if changes.get("status") in ("suspended", "inactive"):
            c.execute(text("UPDATE sessions SET revoked_at = :t WHERE account_id = :a "
                           "AND revoked_at IS NULL"),
                      {"t": security.now(), "a": account_id})
        c.execute(text(f"UPDATE staff_accounts SET {sets} WHERE account_id = :id"),
                  {**changes, "id": account_id})
    if "is_verified" in changes:
        audit.record(audit.ACCOUNT_VERIFY, actor=actor, target_type="account",
                     target_id=account_id, detail={"is_verified": changes["is_verified"]}, ip=ip)
    if "status" in changes:
        audit.record(audit.ACCOUNT_STATUS, actor=actor, target_type="account",
                     target_id=account_id, detail={"status": changes["status"]}, ip=ip)
    other = {k: v for k, v in changes.items() if k in requested and k not in ("is_verified", "status")}
    if other:
        audit.record(audit.ACCOUNT_UPDATE, actor=actor, target_type="account",
                     target_id=account_id, detail={"fields": sorted(other)}, ip=ip)
    return by_id(account_id)


def set_password(account_id, new_password, *, actor=None, ip=None, keep_token=None,
                 action=audit.PASSWORD_RESET):
    """Store a new Argon2id hash and sign the account out everywhere (except keep_token).
    Also clears any lockout. The password itself is never logged or returned."""
    problem = security.password_problem(new_password)
    if problem:
        raise AuthError(400, problem)
    ts = security.now()
    keep = security.token_hash(keep_token) if keep_token else ""
    with engine.begin() as c:
        c.execute(text("UPDATE staff_accounts SET password_hash = :h, updated_at = :t, "
                       "password_changed_at = :t, failed_attempts = 0, locked_until = NULL "
                       "WHERE account_id = :a"),
                  {"h": security.hash_password(new_password), "t": ts, "a": account_id})
        c.execute(text("UPDATE sessions SET revoked_at = :t WHERE account_id = :a "
                       "AND revoked_at IS NULL AND token_hash <> :keep"),
                  {"t": ts, "a": account_id, "keep": keep})
    audit.record(action, actor=actor, target_type="account", target_id=account_id,
                 detail={"sessions_revoked": True}, ip=ip)


def change_own_password(acct, current_password, new_password, *, token=None, ip=None):
    fresh = by_id(acct["account_id"])
    if not fresh or not security.verify_password(fresh["password_hash"], current_password):
        raise AuthError(400, "Your current password is incorrect.")
    if current_password == new_password:
        raise AuthError(400, "Choose a password you have not just used.")
    set_password(acct["account_id"], new_password, actor=acct, ip=ip, keep_token=token,
                 action=audit.PASSWORD_CHANGE)


# -------------------------------------------------------------- login flow ---
def _is_locked(acct):
    lu = acct.get("locked_until")
    return lu is not None and lu > security.now()


def login(username, password, *, ip=None, user_agent=None):
    """Return (account, raw_token) on success; raise AuthError otherwise."""
    username = (username or "").strip()
    rl_key = f"{username.lower()}|{ip or '-'}"
    if security.rate_limited(rl_key):
        audit.record(audit.LOGIN_FAILURE, detail={"username": username, "reason": "rate_limited"}, ip=ip)
        raise AuthError(429, "Too many attempts. Wait a minute and try again.")

    acct = by_login_id(username)
    # Uniform failure message so we don't reveal which accounts exist.
    invalid = AuthError(401, "Incorrect Personnel ID or password.")
    if not acct:
        audit.record(audit.LOGIN_FAILURE, detail={"username": username, "reason": "no_such_user"}, ip=ip)
        raise invalid

    actor = {"account_id": acct["account_id"], "username": acct["username"], "role": acct["role"]}

    if _is_locked(acct):
        audit.record(audit.LOGIN_LOCKED, actor=actor, detail={"locked_until": acct["locked_until"].isoformat()}, ip=ip)
        raise AuthError(423, "Account is temporarily locked. Try again later.")

    if not security.verify_password(acct["password_hash"], password):
        _register_failure(acct, ip, actor)
        raise invalid

    # Password correct — now enforce account state.
    if not acct["is_verified"]:
        audit.record(audit.LOGIN_FAILURE, actor=actor, detail={"reason": "unverified"}, ip=ip)
        raise AuthError(403, "Your account has not been certified yet. Ask an administrator to verify it.")
    if acct["status"] != "active":
        audit.record(audit.LOGIN_FAILURE, actor=actor, detail={"reason": f"status_{acct['status']}"}, ip=ip)
        raise AuthError(403, f"Your account is {acct['status']}. Contact an administrator.")
    if acct["role"] not in ROLES:
        raise AuthError(403, "Your account has no valid role. Contact an administrator.")

    # Success: clear counters, rotate rehash if needed, issue session.
    raw, th = security.new_token()
    with engine.begin() as c:
        upd = {"a": acct["account_id"], "t": security.now()}
        if security.needs_rehash(acct["password_hash"]):
            c.execute(text("UPDATE staff_accounts SET password_hash = :h WHERE account_id = :a"),
                      {"h": security.hash_password(password), "a": acct["account_id"]})
        c.execute(text("UPDATE staff_accounts SET failed_attempts = 0, locked_until = NULL, "
                       "last_login_at = :t WHERE account_id = :a"), upd)
        c.execute(text("INSERT INTO sessions (account_id, token_hash, created_at, expires_at, ip, user_agent) "
                       "VALUES (:a, :th, :c, :e, :ip, :ua)"),
                  {"a": acct["account_id"], "th": th, "c": security.now(),
                   "e": security.session_expiry(), "ip": ip, "ua": (user_agent or "")[:256]})
    security.reset_rate(rl_key)
    audit.record(audit.LOGIN_SUCCESS, actor=actor, ip=ip)
    return by_id(acct["account_id"]), raw


def _register_failure(acct, ip, actor):
    failed = acct["failed_attempts"] + 1
    locked_until = None
    reason = "bad_password"
    if failed >= security.MAX_FAILED:
        locked_until = security.now() + timedelta(minutes=security.LOCKOUT_MINUTES)
        failed = 0  # reset counter; the lock is the penalty
        reason = "locked_out"
    with engine.begin() as c:
        c.execute(text("UPDATE staff_accounts SET failed_attempts = :f, locked_until = :l "
                       "WHERE account_id = :a"),
                  {"f": failed, "l": locked_until, "a": acct["account_id"]})
    audit.record(audit.LOGIN_FAILURE, actor=actor,
                 detail={"reason": reason, "locked": locked_until.isoformat() if locked_until else None}, ip=ip)


# ------------------------------------------------------------- sessions -------
def resolve_session(raw_token):
    """Return the active account for a token, or None if invalid/expired/revoked."""
    if not raw_token:
        return None
    th = security.token_hash(raw_token)
    sess = _row("SELECT * FROM sessions WHERE token_hash = :t", t=th)
    if not sess or sess["revoked_at"] is not None or sess["expires_at"] <= security.now():
        return None
    acct = by_id(sess["account_id"])
    if not acct or acct["status"] != "active" or not acct["is_verified"]:
        return None
    return acct


def logout(raw_token, *, actor=None, ip=None):
    if not raw_token:
        return
    th = security.token_hash(raw_token)
    with engine.begin() as c:
        c.execute(text("UPDATE sessions SET revoked_at = :t WHERE token_hash = :h AND revoked_at IS NULL"),
                  {"t": security.now(), "h": th})
    audit.record(audit.LOGOUT, actor=actor, ip=ip)
