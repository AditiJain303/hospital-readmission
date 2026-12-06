"""Soft deletion and restore of encounters and patients.

Nothing is ever hard-deleted. Deleting sets deleted_at / deleted_by / delete_reason,
which removes the record from worklists, follow-up lists and operational analytics
while keeping predictions, follow-ups, follow-up events and the audit trail intact.
Foreign keys stay ON DELETE RESTRICT, so even a manual DELETE of an encounter that
has a prediction or follow-up is refused by MySQL.

* Deleting an ENCOUNTER hides that one hospital stay. The patient and their other
  encounters are untouched.
* Deleting a PATIENT hides the profile and every encounter that is still active,
  marking those encounters deleted_via='patient'. Restoring the patient brings back
  exactly those encounters (not ones that had been deleted individually before).

Who may delete:
* Administrator: any record, including the historical dataset.
* Nurse / Care Coordinator (certified, active): records they registered themselves
  in the app. A patient profile only if they registered it and every encounter on it.
Restore: Administrator only.
"""
from sqlalchemy import text

from . import audit, security
from .db import engine
from .deps import is_admin
from .auth_db import CLINICAL_ROLES


class RecordError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def _clean_reason(reason):
    reason = (reason or "").strip()
    if len(reason) > 500:
        raise RecordError(422, "Keep the reason under 500 characters.")
    return reason or None


def _owns(acct, row):
    return acct is not None and row.get("created_by") is not None and row["created_by"] == acct["account_id"]


def can_delete_encounter(acct, enc_row) -> bool:
    if not acct or enc_row.get("deleted_at") is not None:
        return False
    if is_admin(acct):
        return True
    return acct["role"] in CLINICAL_ROLES and _owns(acct, enc_row)


def can_delete_patient(acct, patient_row, encounter_rows) -> bool:
    if not acct or patient_row.get("deleted_at") is not None:
        return False
    if is_admin(acct):
        return True
    return (acct["role"] in CLINICAL_ROLES and _owns(acct, patient_row)
            and all(_owns(acct, e) for e in encounter_rows))


def _enc(c, encounter_id, lock=False):
    r = c.execute(text("SELECT encounter_id, patient_nbr, split, created_by, deleted_at, deleted_via "
                       "FROM encounters WHERE encounter_id = :e" + (" FOR UPDATE" if lock else "")),
                  {"e": encounter_id}).mappings().first()
    return dict(r) if r else None


def _pat(c, patient_nbr, lock=False):
    r = c.execute(text("SELECT patient_nbr, created_by, deleted_at FROM patients WHERE patient_nbr = :p"
                       + (" FOR UPDATE" if lock else "")), {"p": patient_nbr}).mappings().first()
    return dict(r) if r else None


def _open_followups(c, where, **p):
    return int(c.execute(text(f"SELECT COUNT(*) FROM followups f JOIN encounters e ON e.encounter_id = f.encounter_id "
                              f"WHERE {where} AND f.status <> 'done'"), p).scalar())


def delete_encounter(encounter_id, acct, reason=None, ip=None):
    reason = _clean_reason(reason)
    with engine.begin() as c:
        e = _enc(c, encounter_id, lock=True)
        if not e:
            raise RecordError(404, "Encounter not found.")
        if e["deleted_at"] is not None:
            raise RecordError(409, "This encounter has already been deleted.")
        if not can_delete_encounter(acct, e):
            audit.record(audit.ACCESS_DENIED, actor=acct, target_type="encounter", target_id=encounter_id,
                         detail={"action": "delete"}, ip=ip, conn=c)
            raise RecordError(403, "You can only delete encounters you registered. Ask an administrator.")
        open_fu = _open_followups(c, "e.encounter_id = :e", e=encounter_id)
        c.execute(text("UPDATE encounters SET deleted_at = :t, deleted_by = :by, delete_reason = :r, "
                       "deleted_via = 'encounter' WHERE encounter_id = :e AND deleted_at IS NULL"),
                  {"t": security.now(), "by": acct["account_id"], "r": reason, "e": encounter_id})
        audit.record(audit.ENCOUNTER_DELETE, actor=acct, target_type="encounter", target_id=encounter_id,
                     detail={"patient_nbr": e["patient_nbr"], "reason": reason, "open_followups": open_fu,
                             "soft": True}, ip=ip, conn=c)
    return {"encounter_id": encounter_id, "patient_nbr": e["patient_nbr"], "deleted": True,
            "open_followups_hidden": open_fu}


def delete_patient(patient_nbr, acct, reason=None, ip=None):
    reason = _clean_reason(reason)
    with engine.begin() as c:
        p = _pat(c, patient_nbr, lock=True)
        if not p:
            raise RecordError(404, "Patient not found.")
        if p["deleted_at"] is not None:
            raise RecordError(409, "This patient profile has already been deleted.")
        encs = [dict(r) for r in c.execute(text(
            "SELECT encounter_id, created_by, deleted_at FROM encounters WHERE patient_nbr = :p FOR UPDATE"),
            {"p": patient_nbr}).mappings()]
        active = [e for e in encs if e["deleted_at"] is None]
        if not can_delete_patient(acct, p, encs):
            audit.record(audit.ACCESS_DENIED, actor=acct, target_type="patient", target_id=patient_nbr,
                         detail={"action": "delete"}, ip=ip, conn=c)
            raise RecordError(403, "You can only delete patient profiles you registered. Ask an administrator.")
        open_fu = _open_followups(c, "e.patient_nbr = :p AND e.deleted_at IS NULL", p=patient_nbr)
        ts = security.now()
        c.execute(text("UPDATE patients SET deleted_at = :t, deleted_by = :by, delete_reason = :r "
                       "WHERE patient_nbr = :p"), {"t": ts, "by": acct["account_id"], "r": reason, "p": patient_nbr})
        c.execute(text("UPDATE encounters SET deleted_at = :t, deleted_by = :by, delete_reason = :r, "
                       "deleted_via = 'patient' WHERE patient_nbr = :p AND deleted_at IS NULL"),
                  {"t": ts, "by": acct["account_id"], "r": reason, "p": patient_nbr})
        audit.record(audit.PATIENT_DELETE, actor=acct, target_type="patient", target_id=patient_nbr,
                     detail={"reason": reason, "encounters_hidden": [e["encounter_id"] for e in active],
                             "open_followups": open_fu, "soft": True}, ip=ip, conn=c)
    return {"patient_nbr": patient_nbr, "deleted": True, "encounters_hidden": len(active),
            "open_followups_hidden": open_fu}


def restore_encounter(encounter_id, acct, ip=None):
    if not is_admin(acct):
        raise RecordError(403, "Only administrators can restore deleted records.")
    with engine.begin() as c:
        e = _enc(c, encounter_id, lock=True)
        if not e:
            raise RecordError(404, "Encounter not found.")
        if e["deleted_at"] is None:
            raise RecordError(409, "This encounter is not deleted.")
        p = _pat(c, e["patient_nbr"])
        if p and p["deleted_at"] is not None:
            raise RecordError(409, f"The whole patient profile ({e['patient_nbr']}) is deleted. Restore the "
                                   "patient instead.")
        c.execute(text("UPDATE encounters SET deleted_at = NULL, deleted_by = NULL, delete_reason = NULL, "
                       "deleted_via = NULL WHERE encounter_id = :e"), {"e": encounter_id})
        audit.record(audit.ENCOUNTER_RESTORE, actor=acct, target_type="encounter", target_id=encounter_id,
                     detail={"patient_nbr": e["patient_nbr"]}, ip=ip, conn=c)
    return {"encounter_id": encounter_id, "restored": True}


def restore_patient(patient_nbr, acct, ip=None):
    if not is_admin(acct):
        raise RecordError(403, "Only administrators can restore deleted records.")
    with engine.begin() as c:
        p = _pat(c, patient_nbr, lock=True)
        if not p:
            raise RecordError(404, "Patient not found.")
        if p["deleted_at"] is None:
            raise RecordError(409, "This patient profile is not deleted.")
        c.execute(text("UPDATE patients SET deleted_at = NULL, deleted_by = NULL, delete_reason = NULL "
                       "WHERE patient_nbr = :p"), {"p": patient_nbr})
        n = c.execute(text("UPDATE encounters SET deleted_at = NULL, deleted_by = NULL, delete_reason = NULL, "
                           "deleted_via = NULL WHERE patient_nbr = :p AND deleted_via = 'patient'"),
                      {"p": patient_nbr}).rowcount
        audit.record(audit.PATIENT_RESTORE, actor=acct, target_type="patient", target_id=patient_nbr,
                     detail={"encounters_restored": n}, ip=ip, conn=c)
    return {"patient_nbr": patient_nbr, "restored": True, "encounters_restored": n}


def list_deleted(limit=200):
    """Soft-deleted records for administrator review."""
    with engine.connect() as c:
        pats = [dict(r) for r in c.execute(text(
            "SELECT p.patient_nbr, p.full_name, p.deleted_at, p.delete_reason, a.username AS deleted_by, "
            "(SELECT COUNT(*) FROM encounters e WHERE e.patient_nbr = p.patient_nbr AND e.deleted_via = 'patient') "
            "AS encounters_hidden FROM patients p LEFT JOIN staff_accounts a ON a.account_id = p.deleted_by "
            "WHERE p.deleted_at IS NOT NULL ORDER BY p.deleted_at DESC LIMIT :n"), {"n": limit}).mappings()]
        encs = [dict(r) for r in c.execute(text(
            "SELECT e.encounter_id, e.patient_nbr, e.split, e.deleted_at, e.delete_reason, e.deleted_via, "
            "a.username AS deleted_by, p.risk_tier, p.discharge_date FROM encounters e "
            "LEFT JOIN staff_accounts a ON a.account_id = e.deleted_by "
            "LEFT JOIN predictions p ON p.encounter_id = e.encounter_id "
            "WHERE e.deleted_at IS NOT NULL ORDER BY e.deleted_at DESC LIMIT :n"), {"n": limit}).mappings()]
    for r in pats + encs:
        r["deleted_at"] = r["deleted_at"].isoformat() + "Z" if r["deleted_at"] else None
        if "split" in r:
            r["source"] = "registered" if r.pop("split") == "new" else "dataset"
    return {"patients": pats, "encounters": encs}
