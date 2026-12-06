"""Append-only audit logging (Milestone A).

Only ever INSERTs into audit_log. Never updates or deletes. `detail` is a JSON
string and must never contain passwords, token values, or full phone numbers.
"""
import json

from sqlalchemy import text

from .db import engine
from .security import now

# Action vocabulary (not enforced, but keep these stable for the viewer/filters).
LOGIN_SUCCESS = "login.success"
LOGIN_FAILURE = "login.failure"
LOGIN_LOCKED = "login.locked"
LOGOUT = "logout"
ACCOUNT_CREATE = "account.create"
ACCOUNT_UPDATE = "account.update"
ACCOUNT_VERIFY = "account.verify"
ACCOUNT_STATUS = "account.status_change"
PATIENT_CREATE = "patient.create"
PATIENT_UPDATE = "patient.update"
PHONE_UPDATE = "patient.phone.update"
PHONE_ACCESS = "patient.phone.access"       # unmasked phone viewed
PREDICTION_RUN = "prediction.run"
PREDICTION_INCOMPLETE = "prediction.incomplete"
FOLLOWUP_CREATE = "followup.create"
FOLLOWUP_UPDATE = "followup.update"
FOLLOWUP_EVENT = "followup.event"
PASSWORD_RESET = "account.password_reset"      # by an administrator
PASSWORD_CHANGE = "account.password_change"    # by the account holder
ENCOUNTER_DELETE = "encounter.delete"
ENCOUNTER_RESTORE = "encounter.restore"
PATIENT_DELETE = "patient.delete"
PATIENT_RESTORE = "patient.restore"
ACCESS_DENIED = "access.denied"

ALL_ACTIONS = [LOGIN_SUCCESS, LOGIN_FAILURE, LOGIN_LOCKED, LOGOUT, ACCOUNT_CREATE, ACCOUNT_UPDATE,
               ACCOUNT_VERIFY, ACCOUNT_STATUS, PASSWORD_RESET, PASSWORD_CHANGE, PATIENT_CREATE,
               PATIENT_UPDATE, PHONE_UPDATE, PHONE_ACCESS, PREDICTION_RUN, PREDICTION_INCOMPLETE,
               FOLLOWUP_CREATE, FOLLOWUP_UPDATE, FOLLOWUP_EVENT, ENCOUNTER_DELETE, ENCOUNTER_RESTORE,
               PATIENT_DELETE, PATIENT_RESTORE, ACCESS_DENIED]


def record(action, *, actor=None, target_type=None, target_id=None,
           detail=None, ip=None, conn=None):
    """Insert one append-only audit row.

    actor: a staff_accounts row-mapping/dict with account_id/username/role, or None.
    detail: a JSON-serialisable object (no secrets).
    """
    row = {
        "at": now(),
        "actor_account_id": actor.get("account_id") if actor else None,
        "actor_username": actor.get("username") if actor else None,
        "actor_role": actor.get("role") if actor else None,
        "action": action,
        "target_type": target_type,
        "target_id": None if target_id is None else str(target_id),
        "detail": json.dumps(detail, default=str) if detail is not None else None,
        "ip": ip,
    }
    sql = text("INSERT INTO audit_log (at, actor_account_id, actor_username, actor_role, "
               "action, target_type, target_id, detail, ip) VALUES "
               "(:at, :actor_account_id, :actor_username, :actor_role, :action, "
               ":target_type, :target_id, :detail, :ip)")
    if conn is not None:          # same transaction as the change it describes
        conn.execute(sql, row)
        return
    with engine.begin() as c:
        c.execute(sql, row)
