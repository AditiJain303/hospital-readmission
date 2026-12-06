"""Vita-Care Bridge API (FastAPI + MySQL).

Run from the project folder (the one containing backend/ and frontend/):
    uvicorn backend.main:app --reload
Interactive docs: http://127.0.0.1:8000/docs

Access model (enforced here):
* Public: model evaluation + aggregate analytics (no patient-level rows except the
  de-identified missed-readmission list that was already public), /health, /api/calendar.
* Signed-in clinical staff (Administrator, Care Coordinator, Nurse): General Worklist,
  registration, follow-ups. Analysts: read-only patient panels.
* Follow-ups: Nurses see the follow-ups assigned to them. Care Coordinators see the ones assigned
  to them plus the ones they created (delegated to a nurse). Administrators see everyone's.
  Notes/history are only returned to the assignee, the creator and administrators.
"""
import json
import math
from datetime import datetime, timedelta
from functools import lru_cache
from typing import Optional

import pandas as pd
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sqlalchemy import bindparam, text

from . import audit, clock, errors, records
from .auth_db import CLINICAL_ROLES, DELEGATE_TO_ROLES
from .db import MEDICATION_DB_COLS, engine
from .deps import (client_ip, current_account, is_admin, is_care_coordinator, is_coordinating, optional_account,
                   require_analyst, require_clinical)
from .labels import (ADM_SOURCE, ADM_TYPE, DB_TO_CSV, MED_LABEL, MEDICATION_COLUMNS,
                     READMITTED_TEXT, DEST, icd9_group, lab)
from .settings import CONTACT_EVENTS, CORS_ORIGINS, DUE_HOURS, OUTCOME_EVENTS, SUGGESTED_ACTIONS
from .routes_auth import router as auth_router
from .routes_patients import router as patients_router

app = FastAPI(title="Vita-Care Bridge API", version="1.2")
app.add_middleware(CORSMiddleware, allow_origins=CORS_ORIGINS, allow_methods=["*"], allow_headers=["*"])
errors.install(app)
app.include_router(auth_router)
app.include_router(patients_router)

ACTIVE = "e.deleted_at IS NULL"          # SQL fragment: encounter not soft-deleted

# Patient and encounter attributes of a scored discharge. They are read from their single source
# (`encounters`, `patients`) instead of being copied onto `predictions` (migration 0003).
# Needs `encounters e` and `patients pt` in the FROM clause; finish rows with pred_labels().
MEDS_ACTIVE_SQL = "(" + " + ".join(f"(e.`{m}` <> 'No')" for m in MEDICATION_DB_COLS) + ")"
PRED_ATTRS = ("e.age AS age_band, pt.gender AS sex, COALESCE(pt.race, 'Not recorded') AS race, "
              "e.admission_type_id, e.diag_1, e.discharge_disposition_id, "
              "e.number_inpatient AS prior_inpatient, e.time_in_hospital AS length_of_stay, "
              f"{MEDS_ACTIVE_SQL} AS meds_active, e.readmit_30 AS readmitted_30d")
PRED_FROM = ("predictions p JOIN encounters e ON e.encounter_id = p.encounter_id "
             "JOIN patients pt ON pt.patient_nbr = e.patient_nbr")


def pred_labels(r):
    """Adds the display labels derived from codes (same functions the model pipeline uses)."""
    r["admission_type"] = lab(ADM_TYPE, r["admission_type_id"])
    r["diag_group"] = icd9_group(r["diag_1"])
    r["discharge_destination"] = lab(DEST, r["discharge_disposition_id"])
    return r


# ----------------------------------------------------------------- helpers ---
def clean(v):
    """JSON-safe value: NaN -> None, numpy -> python."""
    if v is None:
        return None
    if hasattr(v, "item"):
        v = v.item()
    if isinstance(v, float) and math.isnan(v):
        return None
    return v


def rows(sql, **params):
    stmt = text(sql)
    for k, v in params.items():
        if isinstance(v, (list, tuple, set)):
            stmt = stmt.bindparams(bindparam(k, expanding=True))
    with engine.connect() as c:
        return [dict(r._mapping) for r in c.execute(stmt, params)]


def one(sql, **params):
    r = rows(sql, **params)
    return r[0] if r else None


@lru_cache(maxsize=1)
def _run_info():
    return one("SELECT * FROM analysis_runs WHERE run_id = 1")


def run_info():
    r = _run_info()
    if not r:
        _run_info.cache_clear()
        errors.log.error("analysis_runs is empty: run `python -m backend.load_db` on a fresh database")
        raise HTTPException(503, "Risk data is not available yet. Please contact your system administrator.")
    return r


def sim_today():
    """Last SIMULATED discharge day of the historical dataset (not the real date)."""
    return run_info()["sim_today"]


def mean(series):
    s = series.dropna()
    return None if len(s) == 0 else float(s.mean())


def day_param(d, label="Date"):
    if d in (None, ""):
        return None
    if clock.parse_day(d) is None:
        raise HTTPException(422, f"{label} must be a valid date (YYYY-MM-DD).")
    return d


# ---------------------------------------------------------------- follow-ups --
def load_followups(where="1=1", **params):
    """Follow-ups (with events) for active encounters only."""
    fus = rows(f"SELECT f.* FROM followups f JOIN encounters e ON e.encounter_id = f.encounter_id "
               f"WHERE {ACTIVE} AND ({where}) ORDER BY f.followup_id", **params)
    if not fus:
        return []
    ids = [f["followup_id"] for f in fus]
    evs = rows("SELECT * FROM followup_events WHERE followup_id IN :ids ORDER BY at DESC, event_id DESC", ids=ids)
    by = {}
    for e in evs:
        by.setdefault(e["followup_id"], []).append(
            {"event_type": e["event_type"], "note": e["note"] or "", "staff_id": e["staff_id"], "at": e["at"]})
    return [{"id": f["followup_id"], "prediction_id": f["prediction_id"], "encounter_id": f["encounter_id"],
             "action_type": f["action_type"], "assigned_to": f["assigned_to"],
             "override_reason": f["override_reason"], "status": f["status"],
             "created_at": f["created_at"], "due_at": f["due_at"], "events": by.get(f["followup_id"], []),
             "_created_by": f.get("created_by")}
            for f in fus]


def public_fu(fu):
    return {k: v for k, v in fu.items() if not k.startswith("_")} if fu else fu


def is_assignee(acct, fu) -> bool:
    """The follow-up is assigned to the signed-in person's Personnel ID."""
    return bool(acct and fu and acct.get("staff_id")) and fu["assigned_to"] == acct["staff_id"]


def is_creator(acct, fu) -> bool:
    """The signed-in account created (planned) the follow-up."""
    return bool(acct and fu) and fu.get("_created_by") is not None and fu["_created_by"] == acct["account_id"]


def can_view_followup(acct, fu) -> bool:
    """Full detail (notes, history) only for the assignee, whoever created it, or an admin."""
    if not acct or not fu:
        return False
    return is_admin(acct) or is_assignee(acct, fu) or is_creator(acct, fu)


def can_log_followup(acct, fu) -> bool:
    """Outcomes are recorded by the assignee (or an administrator), never by a coordinator on the
    nurse's behalf, and a closed follow-up takes no more outcomes."""
    if not acct or not fu or acct["role"] not in CLINICAL_ROLES or fu["status"] == "done":
        return False
    return is_admin(acct) or is_assignee(acct, fu)


def can_reassign(acct, fu) -> bool:
    """Administrators reassign anything; a Care Coordinator reassigns the OPEN follow-ups they created."""
    if not acct or not fu:
        return False
    if is_admin(acct):
        return True
    return is_care_coordinator(acct) and is_creator(acct, fu) and fu["status"] != "done"


# PATCH fields per relationship to the follow-up (administrators may change every field).
ASSIGNEE_FIELDS = {"status", "action_type", "override_reason", "due_at"}   # the person doing the work
CREATOR_FIELDS = {"assigned_to", "due_at"}                                  # coordinator who delegated it


def check_assignee(acct, assignee, request, target):
    """Raise unless the signed-in person may assign a follow-up to `assignee` (a Personnel ID).
    Administrators: anyone on the staff list, or nobody. Care Coordinators: themselves, or a person
    whose ACCOUNT role is Nurse with an active, verified account. Nurses: only themselves."""
    if assignee is None:
        if is_admin(acct):
            return
        raise HTTPException(400, "Choose who will carry out this follow-up.")
    if acct.get("staff_id") and assignee == acct["staff_id"]:
        return
    if not is_coordinating(acct):
        _deny(acct, request, target, {"action": "assign_other", "to": assignee},
              "You can only assign follow-ups to yourself. A care coordinator or administrator can assign "
              "them to other people.")
    s = one("SELECT s.staff_id, s.name, a.role AS account_role, a.status, a.is_verified FROM staff s "
            "LEFT JOIN staff_accounts a ON a.staff_id = s.staff_id WHERE s.staff_id = :s", s=assignee)
    if not s:
        raise HTTPException(400, "Unknown staff member.")
    if is_admin(acct):
        return
    if s["account_role"] not in DELEGATE_TO_ROLES:
        _deny(acct, request, target, {"action": "assign_other", "to": assignee},
              "Care Coordinators can assign follow-ups to nurses or to themselves.")
    if s["status"] != "active" or not s["is_verified"]:
        raise HTTPException(400, f"{s['name']} does not have an active, verified account, so follow-ups "
                                 "cannot be assigned to them.")


def restricted_fu(fu):
    """What other personnel may see of someone else's follow-up: that it exists, not its contents."""
    return {"id": fu["id"], "prediction_id": fu["prediction_id"], "encounter_id": fu["encounter_id"],
            "action_type": fu["action_type"], "assigned_to": fu["assigned_to"], "override_reason": None,
            "status": fu["status"], "created_at": fu["created_at"], "due_at": fu["due_at"],
            "events": [], "restricted": True, "status_label": status_label(fu)}


def get_followup(fid):
    fu = load_followups("f.followup_id = :fid", fid=fid)
    if not fu:
        raise HTTPException(404, "Follow-up not found.")
    return fu[0]


def status_label(fu):
    if not fu:
        return "Not started"
    if fu["status"] == "done":
        return "Closed"
    last = next((e for e in fu["events"] if e["event_type"] != "Created"), None)
    return last["event_type"] if last else "Assigned"


def _deny(acct, request, target, detail, msg):
    audit.record(audit.ACCESS_DENIED, actor=acct, target_type="followup", target_id=target,
                 detail=detail, ip=client_ip(request) if request else None)
    raise HTTPException(403, msg)


# ------------------------------------------------------- analytics records ---
_records_cache = {"key": None, "df": None}


def _records_fingerprint():
    """Cheap signature of the active, scored records. Changes on every registration,
    deletion or restore, so analytics refresh without restarting the API."""
    r = one(f"SELECT COUNT(*) AS n, COALESCE(MAX(p.seq), 0) AS mx, COALESCE(SUM(p.seq), 0) AS s "
            f"FROM predictions p JOIN encounters e ON e.encounter_id = p.encounter_id "
            f"WHERE {ACTIVE} AND p.status = 'scored'")
    return int(r["n"]), int(r["mx"]), int(r["s"])


def _base_records():
    key = _records_fingerprint()
    if _records_cache["key"] != key:
        df = pd.read_sql(text(
            f"SELECT p.prediction_id AS id, p.discharge_date AS date, {PRED_ATTRS}, "
            "p.risk_tier AS tier, p.probability AS p, p.simulated_contact AS sim_fu, "
            "CASE WHEN e.split = 'new' THEN 'registered' ELSE 'dataset' END AS src "
            f"FROM {PRED_FROM} WHERE {ACTIVE} AND p.status = 'scored' ORDER BY p.seq"), engine)
        df["atype"] = df["admission_type_id"].map(lambda v: lab(ADM_TYPE, v))
        df["dg"] = df["diag_1"].map(icd9_group)
        df["dest"] = df["discharge_disposition_id"].map(lambda v: lab(DEST, v))
        df = df.rename(columns={"age_band": "age", "prior_inpatient": "inp", "length_of_stay": "los",
                                "meds_active": "meds", "readmitted_30d": "y"}).drop(
            columns=["admission_type_id", "diag_1", "discharge_disposition_id"])
        df["meds"] = pd.to_numeric(df["meds"])
        df["p"] = df["p"].round(4)
        df["y"] = pd.to_numeric(df["y"], errors="coerce")       # NULL = outcome not known yet
        _records_cache.update(key=key, df=df)
    return _records_cache["df"]


def records_df():
    """Encounters for operational analytics. fu = simulated contact OR a real logged contact."""
    df = _base_records().copy()
    contacted = {r["prediction_id"] for r in rows(
        "SELECT DISTINCT f.prediction_id FROM followups f JOIN followup_events e "
        "ON e.followup_id = f.followup_id WHERE e.event_type IN :ev", ev=list(CONTACT_EVENTS))}
    df["fu"] = ((df["sim_fu"] == 1) | df["id"].isin(contacted)).astype(int)
    return df


def outcome_known(df):
    return df[df["y"].notna()]


def in_range(df, frm, to):
    if frm:
        df = df[df["date"] >= frm]
    if to:
        df = df[df["date"] <= to]
    return df


def dates_kept(frm, to):
    return {k: v for k, v in (("from", frm), ("to", to)) if v is not None}


def rate(df):
    return mean(df["y"])          # NaN (unknown outcome) rows are skipped, never counted as "no"


def latest_discharge_date():
    r = one(f"SELECT MAX(p.discharge_date) AS d FROM predictions p JOIN encounters e "
            f"ON e.encounter_id = p.encounter_id WHERE {ACTIVE} AND p.status = 'scored' "
            f"AND p.discharge_date <= :t", t=clock.today_iso())
    return r["d"] if r and r["d"] else clock.today_iso()


# =================================================================== routes ==
@app.get("/health")
def health():
    with engine.connect() as c:
        c.execute(text("SELECT 1"))
    return {"status": "ok", "database": "connected"}


@app.get("/api/calendar")
def calendar():
    """Actual vs simulated dates, so the UI can label them and never mix them up."""
    r = run_info()
    return {"today": clock.today_iso(), "now": clock.now_iso(),
            "sim_today": r["sim_today"], "first_date": r["first_date"],
            "latest_discharge_date": latest_discharge_date(),
            "outcome_window_days": clock.OUTCOME_WINDOW_DAYS}


@app.get("/api/model-info")
def model_info():
    r = run_info()
    return {"model_version": r["model_version"], "roc_auc": round(r["roc_auc"], 2), "threshold": r["threshold"],
            "tier_cutoffs": {"medium": r["tier_medium"], "high": r["tier_high"]},
            "overall_recall": round(r["overall_recall"], 4), "n_test": r["n_test"],
            "sim_today": r["sim_today"], "first_date": r["first_date"]}


@app.get("/api/staff")
def staff(_acct=Depends(require_clinical)):
    return [{"id": s["staff_id"], "name": s["name"], "role": s["role"] or ""}
            for s in rows("SELECT * FROM staff ORDER BY staff_id")]


# ------------------------------------------------------------ coordinator ---
@app.get("/api/worklist")
def worklist(date: Optional[str] = None, capacity: int = Query(0, ge=0, le=10000), tier: Optional[str] = None,
             diag_group: Optional[str] = None, acct=Depends(optional_account)):
    """General Worklist: every eligible (scored, not deleted) discharge on a day, ranked by risk.
    Not limited to anyone's assignments.
    Guests (no sign-in) and analysts get a READ-ONLY, de-identified view: only the GUEST_FIELDS
    below, no follow-up information and no actions. Clinical staff get the full view."""
    full = bool(acct) and acct["role"] in CLINICAL_ROLES
    date = day_param(date) or latest_discharge_date()
    preds = [pred_labels(p) for p in rows(
        f"SELECT p.prediction_id, p.encounter_id, {PRED_ATTRS}, p.probability, p.risk_tier, p.reasons, e.split "
        f"FROM {PRED_FROM} WHERE p.discharge_date = :d AND {ACTIVE} AND p.status = 'scored' "
        f"ORDER BY p.probability DESC, p.day_rank, p.prediction_id", d=date)]
    incomplete = one(f"SELECT COUNT(*) AS n FROM predictions p JOIN encounters e ON e.encounter_id = p.encounter_id "
                     f"WHERE p.discharge_date = :d AND {ACTIVE} AND p.status = 'incomplete-data'", d=date)["n"]
    fus = {f["prediction_id"]: f for f in load_followups(
        "f.prediction_id IN (SELECT prediction_id FROM predictions WHERE discharge_date = :d)", d=date)}
    out = []
    for i, p in enumerate(preds):
        fu = fus.get(p["prediction_id"])
        reasons = json.loads(p["reasons"] or "[]")
        out.append({"encounter_id": p["encounter_id"], "prediction_id": p["prediction_id"],
                    "age_band": p["age_band"], "sex": p["sex"], "diag_group": p["diag_group"],
                    "probability": round(p["probability"], 4), "tier": p["risk_tier"],
                    "top_reason": reasons[0] if reasons else "", "rank": i + 1,
                    "followup_id": fu["id"] if fu else None, "followup_status": status_label(fu),
                    "source": "registered" if p["split"] == "new" else "dataset"})
    cap = capacity or 0
    summary = {"discharges": len(out),
               "high": sum(r["tier"] == "High" for r in out),
               "within_capacity": min(cap, len(out)),
               "high_below_cutoff": sum(r["tier"] == "High" and r["rank"] > cap for r in out),
               "assigned_within_capacity": sum(r["rank"] <= cap and bool(r["followup_id"]) for r in out),
               "incomplete": int(incomplete)}
    if tier:
        out = [r for r in out if r["tier"] == tier]
    if diag_group:
        out = [r for r in out if r["diag_group"] == diag_group]
    if not full:   # allow-list, so no personal or follow-up field can ever leak to a guest
        out = [{k: r[k] for k in GUEST_FIELDS} for r in out]
        summary.pop("assigned_within_capacity")
    return {"date": date, "capacity": cap, "summary": summary, "rows": out, "read_only": not full,
            "today": clock.today_iso(), "simulated": date <= sim_today() and
            any(r["source"] == "dataset" for r in out) if out else date <= sim_today()}


# The only worklist fields a guest/analyst receives: de-identified data and the risk prediction.
GUEST_FIELDS = ("encounter_id", "prediction_id", "age_band", "sex", "diag_group", "probability", "tier",
                "top_reason", "rank", "source")


def _encounter_row(encounter_id):
    return one("SELECT e.*, pt.race AS patient_race, pt.gender AS patient_gender, pt.created_by AS patient_created_by, "
               "pt.deleted_at AS patient_deleted_at, p.prediction_id, p.probability, p.risk_tier, p.reasons, "
               "p.discharge_date, p.status AS score_status, a.username AS deleted_by_name "
               "FROM encounters e JOIN patients pt ON pt.patient_nbr = e.patient_nbr "
               "JOIN predictions p ON p.encounter_id = e.encounter_id "
               "LEFT JOIN staff_accounts a ON a.account_id = e.deleted_by "
               "WHERE e.encounter_id = :id", id=encounter_id)


@app.get("/api/encounters/{encounter_id}")
def encounter(encounter_id: int, request: Request, acct=Depends(current_account)):
    if acct["role"] not in (*CLINICAL_ROLES, "Quality Improvement Analyst"):
        raise HTTPException(403, "Your role does not have permission to do this.")
    analyst = acct["role"] not in CLINICAL_ROLES
    r = _encounter_row(encounter_id)
    if not r or (r["deleted_at"] is not None and not is_admin(acct)):
        raise HTTPException(404, "Encounter not found.")
    raw = r
    r = {DB_TO_CSV.get(k, k): clean(v) for k, v in r.items()}
    registered = r["split"] == "new"
    if registered:   # actual date: outcome only once the 30-day window has closed AND it was recorded
        known = r["readmit_30"] is not None and clock.outcome_window_closed(r["discharge_date"])
    else:            # historical dataset on its simulated timeline
        known = r["discharge_date"] < sim_today() and r["readmit_30"] is not None
    fu = load_followups("f.prediction_id = :p", p=r["prediction_id"])
    fu = fu[0] if fu else None
    fu_out = (public_fu(fu) if can_view_followup(acct, fu) else restricted_fu(fu)) if fu and not analyst else None
    siblings = rows("SELECT encounter_id, created_by, deleted_at FROM encounters WHERE patient_nbr = :p",
                    p=r["patient_nbr"])
    patient_row = {"created_by": r["patient_created_by"], "deleted_at": r["patient_deleted_at"]}
    scored = r["score_status"] == "scored"
    return {
        "encounter_id": r["encounter_id"], "prediction_id": r["prediction_id"], "patient_id": r["patient_nbr"],
        "discharge_date": r["discharge_date"], "age_band": r["age"],
        "sex": r["patient_gender"], "race": r["patient_race"] or "Not recorded",
        "probability": round(r["probability"], 4) if scored else None,
        "tier": r["risk_tier"] if scored else None,
        "score_status": r["score_status"], "source": "registered" if registered else "dataset",
        "reasons": json.loads(r["reasons"] or "[]"),
        "admission": {"length_of_stay": r["time_in_hospital"],
                      "admission_type": lab(ADM_TYPE, r["admission_type_id"]),
                      "admission_source": lab(ADM_SOURCE, r["admission_source_id"]),
                      "discharge_destination": lab(DEST, r["discharge_disposition_id"]),
                      "lab_procedures": r["num_lab_procedures"], "procedures": r["num_procedures"],
                      "medications_count": r["num_medications"], "diagnoses_count": r["number_diagnoses"]},
        "diagnoses": [{"position": i, "code": r[f"diag_{i}"], "group": icd9_group(r[f"diag_{i}"])} for i in (1, 2, 3)],
        "medications": [{"name": MED_LABEL[m], "status": r[m]} for m in MEDICATION_COLUMNS
                        if isinstance(r.get(m), str) and r[m] != "No"],
        "labs": {"a1c": r["A1Cresult"], "max_glucose": r["max_glu_serum"]},
        "prior_visits": {"inpatient": r["number_inpatient"], "emergency": r["number_emergency"],
                         "outpatient": r["number_outpatient"]},
        "outcome_known": known,
        "readmitted_30d": bool(r["readmit_30"]) if known else None,
        "followup": fu_out,
        "deleted": ({"at": raw["deleted_at"].isoformat() + "Z", "by": raw["deleted_by_name"],
                     "reason": raw["delete_reason"], "via": raw["deleted_via"]}
                    if raw["deleted_at"] is not None else None),
        "permissions": {
            "can_create_followup": acct["role"] in CLINICAL_ROLES and scored and raw["deleted_at"] is None,
            "can_assign_others": is_coordinating(acct),
            "can_reassign": bool(fu) and can_reassign(acct, fu),
            "can_log_followup": bool(fu) and can_log_followup(acct, fu),
            "can_delete_encounter": records.can_delete_encounter(acct, raw),
            "can_delete_patient": records.can_delete_patient(acct, patient_row, siblings),
            "can_restore": is_admin(acct) and raw["deleted_at"] is not None,
        },
    }


@app.get("/api/patients/{patient_id}")
def patient(patient_id: int, acct=Depends(current_account)):
    p = one("SELECT deleted_at FROM patients WHERE patient_nbr = :p", p=patient_id)
    if not p or (p["deleted_at"] is not None and not is_admin(acct)):
        raise HTTPException(404, "Patient not found.")
    show_deleted = is_admin(acct)
    encs = rows("SELECT encounter_id, time_in_hospital, diag_1, discharge_disposition_id, readmitted, split, "
                "deleted_at FROM encounters WHERE patient_nbr = :p "
                + ("" if show_deleted else "AND deleted_at IS NULL ") + "ORDER BY encounter_id", p=patient_id)
    out = []
    for e in encs:
        item = {"encounter_id": e["encounter_id"], "length_of_stay": e["time_in_hospital"],
                "diag_group": icd9_group(e["diag_1"]), "discharge_destination": lab(DEST, e["discharge_disposition_id"]),
                "readmitted": READMITTED_TEXT.get(e["readmitted"], e["readmitted"]) if e["split"] != "new"
                else "30-day outcome not known yet",
                "deleted": e["deleted_at"] is not None}
        out.append(item)
    return {"patient_id": patient_id, "deleted": p["deleted_at"] is not None, "encounters": out}


class FollowupIn(BaseModel):
    prediction_id: int
    action_type: str
    assigned_to: Optional[str] = None
    override_reason: Optional[str] = None


class FollowupPatch(BaseModel):
    status: Optional[str] = None
    assigned_to: Optional[str] = None
    action_type: Optional[str] = None
    override_reason: Optional[str] = None
    due_at: Optional[str] = None


class EventIn(BaseModel):
    event_type: str
    note: Optional[str] = ""
    staff_id: Optional[str] = None          # ignored: the signed-in person is recorded


@app.post("/api/followups", status_code=201)
def create_followup(body: FollowupIn, request: Request, acct=Depends(require_clinical)):
    p = one(f"SELECT p.prediction_id, p.encounter_id, p.risk_tier, p.status FROM predictions p "
            f"JOIN encounters e ON e.encounter_id = p.encounter_id WHERE p.prediction_id = :p AND {ACTIVE}",
            p=body.prediction_id)
    if not p:
        raise HTTPException(404, "Discharge not found.")
    if p["status"] != "scored":
        raise HTTPException(409, "This patient has no risk score yet (incomplete data), so a follow-up "
                                 "cannot be planned from the worklist.")
    if one("SELECT followup_id FROM followups WHERE prediction_id = :p", p=body.prediction_id):
        raise HTTPException(409, "A follow-up already exists for this discharge.")
    # No assignee given: administrators may leave it unassigned; everyone else takes it themselves.
    assignee = body.assigned_to or None
    if assignee is None and not is_admin(acct):
        assignee = acct.get("staff_id")
        if not assignee:
            if is_care_coordinator(acct):
                raise HTTPException(400, "Choose a nurse to carry out this follow-up.")
            raise HTTPException(403, "Your account is not linked to a Personnel ID, so follow-ups cannot be "
                                     "assigned to you. Ask an administrator.")
    check_assignee(acct, assignee, request, body.prediction_id)
    reason = (body.override_reason or "").strip()[:500] or None
    if body.action_type != SUGGESTED_ACTIONS[p["risk_tier"]] and not reason:
        raise HTTPException(400, "Give a short reason for choosing a different action.")
    if len(body.action_type) > 128:
        raise HTTPException(422, "Action type is too long.")
    with engine.begin() as c:
        nums = [int(r[0][1:]) for r in c.execute(text("SELECT followup_id FROM followups FOR UPDATE"))
                if r[0][1:].isdigit()]
        fid = f"f{(max(nums) + 1 if nums else 1):03d}"
        created = clock.now_iso()
        c.execute(text("INSERT INTO followups (followup_id, prediction_id, encounter_id, action_type, assigned_to, "
                       "override_reason, status, created_at, due_at, created_by, updated_at) "
                       "VALUES (:id, :p, :e, :a, :s, :r, 'assigned', :c, :d, :by, :c)"),
                  {"id": fid, "p": p["prediction_id"], "e": p["encounter_id"], "a": body.action_type,
                   "s": assignee, "r": reason, "c": created, "by": acct["account_id"],
                   "d": clock.add_hours(created, DUE_HOURS.get(p["risk_tier"], 72))})
        c.execute(text("INSERT INTO followup_events (followup_id, event_type, note, staff_id, at) "
                       "VALUES (:id, 'Created', :n, :s, :at)"),
                  {"id": fid, "n": f"Changed from suggestion: {reason}" if reason else "",
                   "s": acct.get("staff_id"), "at": created})
        audit.record(audit.FOLLOWUP_CREATE, actor=acct, target_type="followup", target_id=fid,
                     detail={"prediction_id": p["prediction_id"], "assigned_to": assignee}, ip=client_ip(request), conn=c)
    return public_fu(get_followup(fid))


@app.patch("/api/followups/{fid}")
def update_followup(fid: str, body: FollowupPatch, request: Request, acct=Depends(require_clinical)):
    fu = get_followup(fid)
    admin, assignee, creator = is_admin(acct), is_assignee(acct, fu), is_creator(acct, fu)
    delegator = is_care_coordinator(acct) and creator      # the coordinator who planned and delegated it
    if not (admin or assignee or delegator):
        _deny(acct, request, fid, {"action": "update"}, "This follow-up is assigned to someone else.")
    changes = body.model_dump(exclude_unset=True)
    if changes.get("assigned_to", object()) == fu["assigned_to"]:
        changes.pop("assigned_to")                          # unchanged: not a reassignment
    if not admin:
        # Field-level rules: the assignee works the follow-up (status, outcome-related fields); the
        # coordinator who delegated it manages the assignment. Neither can do the other's part.
        allowed = (ASSIGNEE_FIELDS if assignee else set()) | (CREATOR_FIELDS if delegator else set())
        extra = sorted(set(changes) - allowed)
        if extra:
            if "assigned_to" in extra:
                _deny(acct, request, fid, {"action": "reassign", "to": changes["assigned_to"]},
                      "Only the care coordinator who created this follow-up, or an administrator, can reassign it.")
            _deny(acct, request, fid, {"action": "update", "fields": extra},
                  "Only the person this follow-up is assigned to can update its status or outcome.")
        if fu["status"] == "done" and any(k != "status" or v != "done" for k, v in changes.items()):
            raise HTTPException(409, "This follow-up is closed. Ask an administrator if it needs to be reopened.")
    if "status" in changes and changes["status"] not in ("assigned", "in_progress", "done"):
        raise HTTPException(400, "Status must be assigned, in progress or done.")
    if "assigned_to" in changes:
        changes["assigned_to"] = changes["assigned_to"] or None
        check_assignee(acct, changes["assigned_to"], request, fid)
    if "due_at" in changes:
        try:
            datetime.fromisoformat(changes["due_at"])
        except (TypeError, ValueError):
            raise HTTPException(422, "Due time must be a valid date and time.")
    if changes:
        changes["updated_at"] = clock.now_iso()
        sets = ", ".join(f"{k} = :{k}" for k in changes)
        with engine.begin() as c:
            c.execute(text(f"UPDATE followups SET {sets} WHERE followup_id = :fid"), {**changes, "fid": fid})
            detail = {"fields": sorted(k for k in changes if k != "updated_at")}
            if "assigned_to" in changes:
                detail.update(assigned_from=fu["assigned_to"], assigned_to=changes["assigned_to"])
            audit.record(audit.FOLLOWUP_UPDATE, actor=acct, target_type="followup", target_id=fid,
                         detail=detail, ip=client_ip(request), conn=c)
    return public_fu(get_followup(fid))


@app.post("/api/followups/{fid}/events", status_code=201)
def add_event(fid: str, body: EventIn, request: Request, acct=Depends(require_clinical)):
    fu = get_followup(fid)
    if not (is_admin(acct) or is_assignee(acct, fu)):
        _deny(acct, request, fid, {"action": "log_event"}, "Only the person this follow-up is assigned to can log outcomes.")
    if fu["status"] == "done":      # logging again would silently reopen it
        raise HTTPException(409, "This follow-up is already closed. Ask an administrator if it needs to be reopened.")
    if body.event_type not in OUTCOME_EVENTS:
        raise HTTPException(422, f"Outcome must be one of: {', '.join(OUTCOME_EVENTS)}.")
    now = clock.now_iso()
    with engine.begin() as c:
        c.execute(text("INSERT INTO followup_events (followup_id, event_type, note, staff_id, at) "
                       "VALUES (:id, :t, :n, :s, :at)"),
                  {"id": fid, "t": body.event_type, "n": (body.note or "")[:1000], "s": acct.get("staff_id"),
                   "at": now})
        c.execute(text("UPDATE followups SET status = :st, updated_at = :at WHERE followup_id = :id"),
                  {"st": "done" if body.event_type == "Closed" else "in_progress", "id": fid, "at": now})
        audit.record(audit.FOLLOWUP_EVENT, actor=acct, target_type="followup", target_id=fid,
                     detail={"event_type": body.event_type}, ip=client_ip(request), conn=c)
    return public_fu(get_followup(fid))


def _with_patient(fus):
    if not fus:
        return []
    pats = {p["prediction_id"]: pred_labels(p) for p in rows(
        f"SELECT p.prediction_id, {PRED_ATTRS}, p.risk_tier, p.probability, p.discharge_date "
        f"FROM {PRED_FROM} WHERE p.prediction_id IN :ids", ids=[f["prediction_id"] for f in fus])}
    out = []
    for f in fus:
        p = pats.get(f["prediction_id"], {})
        out.append({**public_fu(f), "last_event": status_label(f), "patient": {
            "age_band": p.get("age_band"), "sex": p.get("sex"), "tier": p.get("risk_tier"),
            "probability": round(p["probability"], 4) if p.get("probability") is not None else None,
            "diag_group": p.get("diag_group"), "discharge_date": p.get("discharge_date")}})
    return out


# SQL scopes for a Care Coordinator's follow-ups (:me_s = their Personnel ID or '', :me_a = account id).
CC_MINE = "f.assigned_to = :me_s"
CC_DELEGATED = "f.created_by = :me_a AND (f.assigned_to IS NULL OR f.assigned_to <> :me_s)"
SCOPES = ("all", "mine", "delegated")


@app.get("/api/followups")
def followups(request: Request, assigned_to: Optional[str] = None, status: Optional[str] = None,
              scope: Optional[str] = None, acct=Depends(require_clinical)):
    """My Follow-ups, limited in the query itself to what the signed-in person may see:
    * Nurse: only follow-ups assigned to them, whatever `assigned_to` says.
    * Care Coordinator: assigned to them, or created by them (delegated). `scope` = mine | delegated
      | all (default) and `assigned_to` (e.g. one nurse) only narrow that set.
    * Administrator: everyone's; `assigned_to` filters by person."""
    if scope not in (None, "", *SCOPES):
        raise HTTPException(422, "Scope must be all, mine or delegated.")
    where, params = ["1=1"], {}
    if is_care_coordinator(acct):
        params.update(me_s=acct.get("staff_id") or "", me_a=acct["account_id"])
        where.append({"mine": CC_MINE, "delegated": CC_DELEGATED}.get(scope, f"({CC_MINE} OR f.created_by = :me_a)"))
    elif not is_admin(acct):
        mine = acct.get("staff_id")
        if assigned_to and assigned_to != mine:
            _deny(acct, request, assigned_to, {"action": "list_other"},
                  "You can only see follow-ups assigned to you.")
        if not mine:
            return []
        assigned_to = mine
    if assigned_to:
        where.append("f.assigned_to = :a")
        params["a"] = assigned_to
    if status:
        where.append("f.status = :st")
        params["st"] = status
    return _with_patient(load_followups(" AND ".join(where), **params))


@app.get("/api/followups/stats")
def followup_stats(acct=Depends(require_clinical)):
    """Live counts for the signed-in person: their own assignments, the ones a Care Coordinator
    delegated to others, and (for admins) everyone's."""
    def counts(where, **p):
        r = rows(f"SELECT f.status, f.due_at FROM followups f JOIN encounters e ON e.encounter_id = f.encounter_id "
                 f"WHERE {ACTIVE} AND {where}", **p)
        now = clock.now_iso()
        return {"total": len(r), "assigned": sum(x["status"] == "assigned" for x in r),
                "in_progress": sum(x["status"] == "in_progress" for x in r),
                "done": sum(x["status"] == "done" for x in r),
                "overdue": sum(x["status"] != "done" and x["due_at"] < now for x in r)}
    out = {"mine": counts("f.assigned_to = :a", a=acct.get("staff_id")) if acct.get("staff_id") else None}
    if is_care_coordinator(acct):
        out["delegated"] = counts(CC_DELEGATED, me_s=acct.get("staff_id") or "", me_a=acct["account_id"])
    if is_admin(acct):
        out["all"] = counts("1=1")
    return out


@app.get("/api/followups/assignees")
def followup_assignees(acct=Depends(require_clinical)):
    """People the signed-in person may assign a follow-up to (same rules as check_assignee).
    Only the name, job title and access role are returned, never account details."""
    me = acct.get("staff_id")
    out = []
    for r in rows("SELECT s.staff_id, s.name, s.role AS job_title, a.role AS account_role, a.status, a.is_verified "
                  "FROM staff s LEFT JOIN staff_accounts a ON a.staff_id = s.staff_id ORDER BY s.staff_id"):
        if r["staff_id"] == me:
            ok = True
        elif is_admin(acct):
            ok = bool(r["job_title"])        # as before: anyone on the staff list with a job title
        elif is_care_coordinator(acct):
            ok = r["account_role"] in DELEGATE_TO_ROLES and r["status"] == "active" and bool(r["is_verified"])
        else:
            ok = False
        if ok:
            out.append({"id": r["staff_id"], "name": r["name"], "role": r["job_title"] or "",
                        "account_role": r["account_role"], "self": r["staff_id"] == me})
    return out


@app.post("/api/score/{encounter_id}")
def rescore(encounter_id: int, acct=Depends(require_clinical)):
    """Score one stored encounter live with the model (diagnostic; the app uses stored scores)."""
    r = one(f"SELECT e.* FROM encounters e WHERE e.encounter_id = :id AND {ACTIVE}", id=encounter_id)
    if not r:
        raise HTTPException(404, "Encounter not found.")
    try:
        import model_utils   # noqa: loads the .pkl on first use (backend/ is on sys.path via registration)
        s = model_utils.score(pd.DataFrame([r])).iloc[0]
    except Exception:
        errors.log.exception("live re-score failed for encounter %s", encounter_id)
        raise HTTPException(502, "The risk model could not score this encounter. Please try again later.")
    return {"encounter_id": encounter_id, "probability": float(s["probability"]),
            "predicted_class": int(s["predicted_class"]), "tier": s["risk_tier"],
            "model_version": s["model_version"]}


# ---------------------------------------------------------------- analyst ---
def tier_rows(df):
    return [{"tier": t, "n": int((df["tier"] == t).sum()), "readmission_rate": rate(df[df["tier"] == t])}
            for t in ("High", "Medium", "Low")]


def grp(df):
    return {"n": int(len(df)), "readmission_rate": rate(df)}


def operations():
    """Live operational counts straight from the transactional tables."""
    fu = {r["status"]: int(r["n"]) for r in rows(
        f"SELECT f.status, COUNT(*) AS n FROM followups f JOIN encounters e ON e.encounter_id = f.encounter_id "
        f"WHERE {ACTIVE} GROUP BY f.status")}
    overdue = one(f"SELECT COUNT(*) AS n FROM followups f JOIN encounters e ON e.encounter_id = f.encounter_id "
                  f"WHERE {ACTIVE} AND f.status <> 'done' AND f.due_at < :now", now=clock.now_iso())["n"]
    reg = one("SELECT SUM(e.deleted_at IS NULL) AS active, SUM(e.deleted_at IS NOT NULL) AS deleted, "
              "SUM(e.deleted_at IS NULL AND p.status = 'incomplete-data') AS incomplete "
              "FROM encounters e LEFT JOIN predictions p ON p.encounter_id = e.encounter_id WHERE e.split = 'new'")
    deleted_all = one("SELECT COUNT(*) AS n FROM encounters WHERE deleted_at IS NOT NULL")["n"]
    return {"followups_assigned": fu.get("assigned", 0), "followups_in_progress": fu.get("in_progress", 0),
            "followups_done": fu.get("done", 0), "followups_total": sum(fu.values()),
            "followups_overdue": int(overdue),
            "registered_encounters": int(reg["active"] or 0), "registered_incomplete": int(reg["incomplete"] or 0),
            "deleted_encounters": int(deleted_all), "as_of": clock.now_iso()}


@app.get("/api/overview")
def overview(from_: Optional[str] = Query(None, alias="from"), to: Optional[str] = None,
             _acct=Depends(require_analyst)):
    from_, to = day_param(from_, "Start date"), day_param(to, "End date")
    df = in_range(records_df(), from_, to)
    today = sim_today()
    # Follow-up effect: dataset rows on their simulated timeline, registered rows as they happen
    past = df[((df["src"] == "dataset") & (df["date"] < today)) | (df["src"] == "registered")]
    contacted, not_contacted = past[past["fu"] == 1], past[past["fu"] != 1]
    high_past = past[past["tier"] == "High"]
    start = datetime.fromisoformat(run_info()["first_date"])
    week = df["date"].map(lambda d: (datetime.fromisoformat(d) - start).days // 7)
    weekly = [{"week_start": (start + timedelta(days=7 * int(w))).date().isoformat(), "n": int(len(g)),
               "readmission_rate": rate(g)} for w, g in df.groupby(week)]
    tiers = tier_rows(df)
    known = outcome_known(df)
    return dates_kept(from_, to) | {"n": int(len(df)), "readmitted": int(known["y"].sum()),
            "readmission_rate": rate(df), "high_share": tiers[0]["n"] / len(df) if len(df) else None,
            "followups_completed": int(len(contacted)),
            "followups_eligible": int((past["tier"] != "Low").sum()),
            "contacted": grp(contacted), "not_contacted": grp(not_contacted),
            "high_contacted": grp(high_past[high_past["fu"] == 1]),
            "high_not_contacted": grp(high_past[high_past["fu"] != 1]),
            "weekly": weekly, "tiers": tiers, "simulated": ["dates", "follow-ups"],
            "outcome_pending": int(len(df) - len(known)),
            "registered": int((df["src"] == "registered").sum()),
            "operations": operations()}


def group_share(missed, allr, key, limit=None):
    mc, ac = missed[key].value_counts().to_dict(), allr[key].value_counts(sort=False).to_dict()
    groups = sorted(ac, key=lambda g: -ac[g])
    other = None
    if limit and len(groups) > limit:
        rest, groups = groups[limit:], groups[:limit]
        other = {"group": "All other", "missed_n": sum(mc.get(g, 0) for g in rest), "all_n": sum(ac[g] for g in rest)}
    if key == "age":
        groups.sort()
    out = [{"group": g, "missed_n": int(mc.get(g, 0)), "all_n": int(ac[g])} for g in groups]
    if other:
        out.append(other)
    for g in out:
        ms = g["missed_n"] / len(missed) if len(missed) else 0
        a = g["all_n"] / len(allr) if len(allr) else 0
        g.update({"missed_share": ms, "all_share": a, "ratio": ms / a if a else None})
    return out


@app.get("/api/analytics/missed")
def missed(from_: Optional[str] = Query(None, alias="from"), to: Optional[str] = None,
           _acct=Depends(require_analyst)):
    from_, to = day_param(from_, "Start date"), day_param(to, "End date")
    df = outcome_known(in_range(_base_records(), from_, to))     # outcome-based: known outcomes only
    readm = df[df["y"] == 1]
    miss = readm[readm["tier"] == "Low"].sort_values("p", ascending=False, kind="stable")
    return dates_kept(from_, to) | {"n": int(len(df)), "readmitted_n": int(len(readm)), "missed_n": int(len(miss)),
            "breakdowns": {"age": group_share(miss, readm, "age"), "diag_group": group_share(miss, readm, "dg"),
                           "discharge_destination": group_share(miss, readm, "dest", 6)},
            "cases": [{"encounter_id": int(r.id), "discharge_date": r.date, "age_band": r.age, "sex": r.sex,
                       "diag_group": r.dg, "discharge_destination": r.dest, "probability": float(r.p),
                       "prior_inpatient": int(r.inp), "length_of_stay": int(r.los)} for r in miss.itertuples()]}


METRIC_COLS = ["n", "readmission_rate", "recall", "precision", "fnr", "roc_auc"]


@app.get("/api/analytics/subgroups")
def subgroups(group: str = "age", _acct=Depends(require_analyst)):
    """Model evaluation on the held-out test set (static, from load_db). Not operational data."""
    allm = rows("SELECT * FROM subgroup_metrics ORDER BY group_value")
    overall = next(m for m in allm if m["group_type"] == "overall")
    return {"group": group, "overall": {k: clean(overall[k]) for k in METRIC_COLS},
            "rows": [{"group": m["group_value"], **{k: clean(m[k]) for k in METRIC_COLS}}
                     for m in allm if m["group_type"] == group]}


@app.get("/api/analytics/diagnosis-combos")
def diagnosis_combos(min_n: int = 0, _acct=Depends(require_analyst)):
    overall = one("SELECT readmission_rate FROM subgroup_metrics WHERE group_type = 'overall'")
    return {"overall_rate": overall["readmission_rate"],
            "rows": rows("SELECT combination, n, readmission_rate, lift, avg_risk FROM diagnosis_combos "
                         "WHERE n >= :m ORDER BY n DESC", m=min_n)}


def _csv(v):
    return [x for x in v.split(",") if x] if v else None


@app.get("/api/cohorts")
def cohorts(age: Optional[str] = None, diag_group: Optional[str] = None,
            discharge_destination: Optional[str] = None, prior_inpatient: Optional[str] = None,
            los_min: Optional[float] = None, los_max: Optional[float] = None,
            meds_min: Optional[float] = None, meds_max: Optional[float] = None,
            _acct=Depends(require_analyst)):
    # Age band and primary diagnosis group are single-choice filters.
    for label, vals in (("age band", _csv(age)), ("primary diagnosis group", _csv(diag_group))):
        if vals and len(vals) > 1:
            raise HTTPException(422, f"Choose one {label} at a time.")
    allr = _base_records()
    df = allr
    for col, vals in (("age", _csv(age)), ("dg", _csv(diag_group)), ("dest", _csv(discharge_destination))):
        if vals:
            df = df[df[col].isin(vals)]
    if prior_inpatient not in (None, ""):
        if prior_inpatient != "2+" and not prior_inpatient.isdigit():
            raise HTTPException(422, "Prior inpatient stays must be a number or 2+.")
        df = df[df["inp"] >= 2] if prior_inpatient == "2+" else df[df["inp"] == int(prior_inpatient)]
    for col, lo, hi in (("los", los_min, los_max), ("meds", meds_min, meds_max)):
        if lo is not None:
            df = df[df[col] >= lo]
        if hi is not None:
            df = df[df[col] <= hi]

    def summary(d):
        return {"n": int(len(d)), "readmission_rate": rate(d), "avg_risk": mean(d["p"]),
                "tier_counts": {t: int((d["tier"] == t).sum()) for t in ("High", "Medium", "Low")}}
    return {"cohort": summary(df), "everyone": summary(allr)}


@app.get("/api/analytics/profiles")
def profiles(_acct=Depends(require_analyst)):
    return rows("SELECT age_band, diag_group, prior_inpatient, n, share_of_high, readmission_rate "
                "FROM high_risk_profiles ORDER BY n DESC, id")


@app.get("/api/analytics/factors")
def factors(_acct=Depends(require_analyst)):
    return {"method": "Mean decrease in impurity, summed over one-hot columns",
            "factors": rows("SELECT feature, importance FROM feature_importance ORDER BY `rank`"
                            if engine.dialect.name == "mysql" else
                            "SELECT feature, importance FROM feature_importance ORDER BY rank")}

# Serve frontend
from fastapi.staticfiles import StaticFiles
from pathlib import Path

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"

app.mount(
    "/",
    StaticFiles(directory=str(FRONTEND_DIR), html=True),
    name="frontend"
)

