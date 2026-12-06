"""Patient registration, contact details, reference lists, and soft delete / restore.

RBAC (enforced here, not in the browser):
- register / update phone: clinical staff (Administrator, Nurse, Care Coordinator)
- read phone: signed-in staff; masked unless the role has phone access and asks for it
  (every unmasked read is audited)
- delete: see records.py; restore + deleted-record review: Administrator
"""
from typing import Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import text

from . import audit, phones, records, registration
from .auth_db import CLINICAL_ROLES
from .db import MEDICATION_DB_COLS, MEDICATION_STATUSES, engine
from .deps import client_ip, is_admin, require_admin, require_clinical
from .labels import MED_LABEL, MEDICATION_COLUMNS
from .records import RecordError
from .registration import RegistrationError

router = APIRouter()

PHONE_ACCESS_ROLES = set(CLINICAL_ROLES)


class RegisterIn(BaseModel):
    patient_nbr: Optional[int] = None
    full_name: Optional[str] = None
    phone_number: Optional[str] = None
    alternate_phone_number: Optional[str] = None
    gender: Optional[str] = None
    race: Optional[str] = None
    discharge_date: Optional[str] = None          # actual discharge date; defaults to today
    age: Optional[str] = None
    admission_type_id: Optional[int] = None
    admission_source_id: Optional[int] = None
    discharge_disposition_id: Optional[int] = None
    time_in_hospital: Optional[int] = None
    num_lab_procedures: Optional[int] = None
    num_procedures: Optional[int] = None
    num_medications: Optional[int] = None
    number_outpatient: Optional[int] = None
    number_emergency: Optional[int] = None
    number_inpatient: Optional[int] = None
    number_diagnoses: Optional[int] = None
    diag_1: Optional[str] = None
    diag_2: Optional[str] = None
    diag_3: Optional[str] = None
    medical_specialty: Optional[str] = None
    max_glu_serum: Optional[str] = None
    A1Cresult: Optional[str] = None
    change: Optional[str] = None
    medications: Optional[dict[str, str]] = None   # {"insulin": "Up", "metformin": "Steady", ...}


class PhonePatch(BaseModel):
    phone_number: Optional[str] = None
    alternate_phone_number: Optional[str] = None
    full_name: Optional[str] = None


class DeleteIn(BaseModel):
    reason: Optional[str] = None


def _patient_row(patient_nbr):
    with engine.connect() as c:
        r = c.execute(text("SELECT * FROM patients WHERE patient_nbr = :p"),
                      {"p": patient_nbr}).mappings().first()
    return dict(r) if r else None


def _phone_view(row, acct, *, patient_nbr, ip, want_full):
    full_allowed = acct is not None and acct["role"] in PHONE_ACCESS_ROLES
    show_full = want_full and full_allowed
    phone = row.get("phone_number")
    alt = row.get("alternate_phone_number")
    if show_full and (phone or alt):
        audit.record(audit.PHONE_ACCESS, actor=acct, target_type="patient",
                     target_id=patient_nbr, detail={"unmasked": True}, ip=ip)
        return {"phone_number": phone, "alternate_phone_number": alt, "masked": False,
                "can_unmask": full_allowed}
    return {"phone_number": phones.mask(phone), "alternate_phone_number": phones.mask(alt),
            "masked": True, "can_unmask": full_allowed}


def _rec_err(e):
    return HTTPException(e.status, e.message)


# -------------------------------------------------------------- reference ---
@router.get("/api/reference")
def reference():
    """Option lists for the registration form, read from the lookup tables."""
    with engine.connect() as c:
        def lk(t):
            return [{"id": int(r[0]), "label": r[1]} for r in c.execute(text(
                f"SELECT {t}_id, description FROM {t} WHERE description NOT IN ('NULL','Not Mapped') "
                f"ORDER BY {t}_id"))]
        specialties = [r[0] for r in c.execute(text(
            "SELECT medical_specialty FROM encounters WHERE medical_specialty IS NOT NULL "
            "GROUP BY medical_specialty ORDER BY COUNT(*) DESC LIMIT 40"))]
        meds = [{"key": r[0], "label": r[1], "is_combination": bool(r[2])} for r in c.execute(text(
            "SELECT column_name, display_name, is_combination FROM medications ORDER BY medication_id"))]
        adm_type, adm_src, dest = lk("admission_type"), lk("admission_source"), lk("discharge_disposition")
    if not meds:   # medications table not migrated yet
        meds = [{"key": col, "label": MED_LABEL[m], "is_combination": "-" in m}
                for m, col in zip(MEDICATION_COLUMNS, MEDICATION_DB_COLS)]
    return {"admission_type": adm_type, "admission_source": adm_src,
            "discharge_disposition": [d for d in dest if d["id"] not in registration.EXPIRED_IDS],
            "medical_specialty": specialties, "medications": meds,
            "medication_statuses": list(MEDICATION_STATUSES),
            "age_bands": registration.AGE_BANDS, "genders": registration.GENDERS,
            "races": registration.RACES, "a1c": registration.A1C_VALUES,
            "glucose": registration.GLUCOSE_VALUES}


# ----------------------------------------------------------- registration ---
@router.post("/api/patients/register", status_code=201)
def register(body: RegisterIn, request: Request, acct=Depends(require_clinical)):
    try:
        return registration.register_patient(
            body.model_dump(exclude_none=True), actor=acct, ip=client_ip(request))
    except RegistrationError as e:
        raise HTTPException(e.status, e.message)


@router.get("/api/patients/{patient_nbr}/contact")
def patient_contact(patient_nbr: int, request: Request, full: bool = Query(False),
                    acct=Depends(require_clinical)):
    row = _patient_row(patient_nbr)
    if not row or (row.get("deleted_at") is not None and not is_admin(acct)):
        raise HTTPException(404, "Patient not found.")
    view = _phone_view(row, acct, patient_nbr=patient_nbr, ip=client_ip(request), want_full=full)
    return {"patient_nbr": patient_nbr, "full_name": row.get("full_name"), **view}


@router.patch("/api/patients/{patient_nbr}/contact")
def update_contact(patient_nbr: int, body: PhonePatch, request: Request, acct=Depends(require_clinical)):
    if body.phone_number is None and body.alternate_phone_number is None and body.full_name is None:
        raise HTTPException(400, "Provide a phone number, alternate number, or name to update.")
    try:
        row = registration.update_phone(
            patient_nbr, phone_number=body.phone_number,
            alternate_phone_number=body.alternate_phone_number, full_name=body.full_name,
            actor=acct, ip=client_ip(request))
    except RegistrationError as e:
        raise HTTPException(e.status, e.message)
    return {"patient_nbr": patient_nbr, "full_name": row.get("full_name"),
            "phone_number": phones.mask(row.get("phone_number")),
            "alternate_phone_number": phones.mask(row.get("alternate_phone_number")), "masked": True}


# ------------------------------------------------------- delete / restore ---
@router.delete("/api/encounters/{encounter_id}")
def delete_encounter(encounter_id: int, request: Request, body: Optional[DeleteIn] = Body(None),
                     acct=Depends(require_clinical)):
    try:
        return records.delete_encounter(encounter_id, acct, (body or DeleteIn()).reason, ip=client_ip(request))
    except RecordError as e:
        raise _rec_err(e)


@router.delete("/api/patients/{patient_nbr}")
def delete_patient(patient_nbr: int, request: Request, body: Optional[DeleteIn] = Body(None),
                   acct=Depends(require_clinical)):
    try:
        return records.delete_patient(patient_nbr, acct, (body or DeleteIn()).reason, ip=client_ip(request))
    except RecordError as e:
        raise _rec_err(e)


@router.post("/api/encounters/{encounter_id}/restore")
def restore_encounter(encounter_id: int, request: Request, acct=Depends(require_admin)):
    try:
        return records.restore_encounter(encounter_id, acct, ip=client_ip(request))
    except RecordError as e:
        raise _rec_err(e)


@router.post("/api/patients/{patient_nbr}/restore")
def restore_patient(patient_nbr: int, request: Request, acct=Depends(require_admin)):
    try:
        return records.restore_patient(patient_nbr, acct, ip=client_ip(request))
    except RecordError as e:
        raise _rec_err(e)


@router.get("/api/admin/deleted")
def admin_deleted(_admin=Depends(require_admin)):
    return records.list_deleted()
