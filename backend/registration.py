"""Patient registration + ML scoring.

Flow (one database transaction, so a failure leaves nothing half-written):
  validate -> upsert the patient (patients) -> insert the encounter (encounters)
  -> if every model input is present: score with the saved Random Forest using
     model_utils.preprocess (the exact training feature engineering) and store
     probability / tier / class / reasons, status='scored'
  -> otherwise store status='incomplete-data' with NO fabricated score.

Model inputs from medications: the Random Forest does not take the 23 drug columns
directly. Training (Random_forest.py) turned them into two features, and so does
model_utils.preprocess:
    n_meds_active  = number of the 23 drugs whose status is not "No"
    n_meds_changed = number of the 23 drugs whose status is "Up" or "Down"
So registration collects all 23 statuses and stores them in the flat encounter
columns; preprocess derives the two features from them. Nothing is weighted by hand.

Outcome: a registered encounter's 30-day readmission is unknown, so readmit_30 and
predictions.readmitted_30d are stored as NULL (never as 0 = "not readmitted").
"""
import json
import re
import sys
from datetime import timedelta
from pathlib import Path

import pandas as pd
from sqlalchemy import text

from . import audit, clock, phones, security
from .db import INT_COLS, LOOKUP_INT_COLS, MEDICATION_DB_COLS, MEDICATION_STATUSES, engine
from .labels import MEDICATION_COLUMNS
from .labels import reasons as reason_fn

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

# Raw inputs the model needs for a meaningful score. "medications" means the
# medication statuses were provided (all 23; any not listed are explicitly "No").
MANDATORY_FIELDS = [
    "age", "admission_type_id", "discharge_disposition_id", "admission_source_id",
    "time_in_hospital", "num_lab_procedures", "num_procedures", "num_medications",
    "number_outpatient", "number_emergency", "number_inpatient", "number_diagnoses",
    "diag_1", "medications",
]
FIELD_LABELS = {
    "age": "age band", "admission_type_id": "admission type", "admission_source_id": "admitted from",
    "discharge_disposition_id": "discharged to", "time_in_hospital": "length of stay",
    "num_lab_procedures": "lab procedures", "num_procedures": "procedures",
    "num_medications": "medications given", "number_outpatient": "prior outpatient visits",
    "number_emergency": "prior emergency visits", "number_inpatient": "prior inpatient stays",
    "number_diagnoses": "diagnoses recorded", "diag_1": "primary diagnosis",
    "medications": "diabetes medications",
}

AGE_BANDS = ["[0-10)", "[10-20)", "[20-30)", "[30-40)", "[40-50)", "[50-60)", "[60-70)",
             "[70-80)", "[80-90)", "[90-100)"]
GENDERS = ["Female", "Male", "Unknown/Invalid"]
RACES = ["Caucasian", "AfricanAmerican", "Hispanic", "Asian", "Other"]
A1C_VALUES = [">7", ">8", "Norm"]
GLUCOSE_VALUES = [">200", ">300", "Norm"]
CHANGE_VALUES = ["Ch", "No"]
EXPIRED_IDS = {11, 19, 20, 21}          # excluded from training: patient died
INT_LIMITS = {"time_in_hospital": (1, 365), "number_diagnoses": (1, 100)}
ICD9 = re.compile(r"^(V\d{2}(\.\d{1,2})?|E\d{3}(\.\d)?|\d{3}(\.\d{1,2})?)$", re.I)
MAX_BACKDATE_DAYS = 365

# accepted medication keys: CSV name ("glyburide-metformin") or DB name ("glyburide_metformin")
MED_KEY = {**{m: m.replace("-", "_") for m in MEDICATION_COLUMNS}, **{c: c for c in MEDICATION_DB_COLS}}


class RegistrationError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def _blank(v):
    return v is None or (isinstance(v, str) and not v.strip())


def missing_mandatory(enc: dict):
    """Return the mandatory model inputs that are absent/blank."""
    return [f for f in MANDATORY_FIELDS if _blank(enc.get(f))]


def normalise_medications(meds):
    """Validate a {medication: status} mapping. Returns all 23 DB columns -> status,
    or None when medications were not provided at all."""
    if meds is None:
        return None
    if not isinstance(meds, dict):
        raise RegistrationError(422, "Diabetes medications must be sent as a list of medication statuses.")
    out = {c: "No" for c in MEDICATION_DB_COLS}
    for k, v in meds.items():
        col = MED_KEY.get(str(k).strip().lower())
        if not col:
            raise RegistrationError(422, f"Unknown diabetes medication: {k}.")
        status = str(v or "").strip().capitalize()
        if status not in MEDICATION_STATUSES:
            raise RegistrationError(422, f"{k}: status must be one of {', '.join(MEDICATION_STATUSES)}.")
        out[col] = status
    return out


def medication_features(meds_by_col: dict) -> dict:
    """The two model features, computed the way training computed them (for display)."""
    vals = list(meds_by_col.values())
    return {"n_meds_active": sum(v != "No" for v in vals),
            "n_meds_changed": sum(v in ("Up", "Down") for v in vals)}


def _lookup_ids(c, table):
    return {int(r[0]) for r in c.execute(text(f"SELECT {table}_id FROM {table}"))}


def _validate(data, c):
    """Return (patient_fields, encounter_fields, medications, discharge_date) or raise 422."""
    def bad(msg):
        raise RegistrationError(422, msg)

    enc = {}
    for col in INT_COLS:
        v = data.get(col)
        if _blank(v):
            continue
        try:
            iv = int(v)
            if isinstance(v, float) and not v.is_integer():
                raise ValueError
        except (TypeError, ValueError):
            bad(f"{FIELD_LABELS.get(col, col).capitalize()} must be a whole number.")
        lo, hi = INT_LIMITS.get(col, (0, 1000))
        if not lo <= iv <= hi:
            bad(f"{FIELD_LABELS.get(col, col).capitalize()} must be between {lo} and {hi}.")
        enc[col] = iv
    for col in LOOKUP_INT_COLS:
        if col in enc and enc[col] not in _lookup_ids(c, col[:-3]):
            bad(f"{FIELD_LABELS[col].capitalize()}: code {enc[col]} is not a recognised option.")
    if enc.get("discharge_disposition_id") in EXPIRED_IDS:
        bad("Readmission risk is not calculated for patients who died during the admission.")

    def choice(col, allowed, label):
        v = data.get(col)
        if _blank(v):
            return
        if v not in allowed:
            bad(f"{label} must be one of: {', '.join(allowed)}.")
        enc[col] = v
    choice("age", AGE_BANDS, "Age band")
    choice("A1Cresult", A1C_VALUES, "A1C result")
    choice("max_glu_serum", GLUCOSE_VALUES, "Max glucose")
    choice("change", CHANGE_VALUES, "Medication change")
    for col in ("diag_1", "diag_2", "diag_3"):
        v = data.get(col)
        if _blank(v):
            continue
        v = str(v).strip().upper()
        if not ICD9.match(v):
            bad(f"{FIELD_LABELS.get(col, col).capitalize() if col == 'diag_1' else col.replace('diag_', 'Diagnosis ')}"
                f" '{v}' is not a valid ICD-9 code (examples: 428, 250.01, V45, E888).")
        enc[col] = v
    if not _blank(data.get("medical_specialty")):
        enc["medical_specialty"] = str(data["medical_specialty"]).strip()[:64]

    pat = {}
    for col, allowed, label in (("gender", GENDERS, "Sex"), ("race", RACES, "Race")):
        v = data.get(col)
        if not _blank(v):
            if v not in allowed:
                bad(f"{label} must be one of: {', '.join(allowed)}.")
            pat[col] = v

    meds = normalise_medications(data.get("medications"))
    if meds is not None:
        enc.update(meds)
        # diabetesMed is fully determined by the statuses in the source data
        enc["diabetesMed"] = "Yes" if any(v != "No" for v in meds.values()) else "No"
        if "change" not in enc:
            enc["change"] = "Ch" if any(v in ("Up", "Down") for v in meds.values()) else "No"

    dd = data.get("discharge_date")
    if _blank(dd):
        day = clock.today()
    else:
        day = clock.parse_day(str(dd))
        if day is None:
            bad("Discharge date must be a valid date (YYYY-MM-DD).")
        if day > clock.today():
            bad("Discharge date cannot be in the future.")
        if day < clock.today() - timedelta(days=MAX_BACKDATE_DAYS):
            bad(f"Discharge date cannot be more than {MAX_BACKDATE_DAYS} days ago.")
    return pat, enc, meds, day.isoformat()


def _next_id(c, table, col):
    lock = " FOR UPDATE" if engine.dialect.name == "mysql" else ""
    v = c.execute(text(f"SELECT COALESCE(MAX({col}), 0) FROM {table}{lock}")).scalar()
    return int(v) + 1


def _run_id(c):
    rid = c.execute(text("SELECT MIN(run_id) FROM analysis_runs")).scalar()
    if rid is None:
        raise RegistrationError(503, "Risk scoring is not set up yet. Please contact your system administrator.")
    return int(rid)


def register_patient(data: dict, *, actor=None, ip=None):
    """Create (or reuse) a patient + a new encounter, and score it if complete."""
    patient_nbr = data.get("patient_nbr")
    if patient_nbr not in (None, ""):
        try:
            patient_nbr = int(patient_nbr)
        except (TypeError, ValueError):
            raise RegistrationError(422, "Existing patient ID must be a number.")
    else:
        patient_nbr = None

    with engine.begin() as c:
        pat_fields, enc, meds, discharge_date = _validate(data, c)
        existing = None
        if patient_nbr is not None:
            existing = c.execute(text("SELECT * FROM patients WHERE patient_nbr = :p"),
                                 {"p": patient_nbr}).mappings().first()
            if not existing:
                raise RegistrationError(404, f"No patient with ID {patient_nbr}. Leave the field blank to "
                                             "register a new patient.")
            if existing["deleted_at"] is not None:
                raise RegistrationError(409, f"Patient {patient_nbr} has been deleted. An administrator can "
                                             "restore the profile first.")

        # ---- phone (required for a brand-new patient) ----
        phone = alt = None
        try:
            if existing is None or not _blank(data.get("phone_number")):
                phone = phones.validate(data.get("phone_number"))
            if not _blank(data.get("alternate_phone_number")):
                alt = phones.validate(data.get("alternate_phone_number"))
        except phones.PhoneError as e:
            raise RegistrationError(422, str(e))
        full_name = (data.get("full_name") or "").strip()[:128] or None

        # ---- duplicate prevention ----
        if existing is None and full_name:
            twin = c.execute(text("SELECT patient_nbr FROM patients WHERE phone_number = :ph AND full_name = :n "
                                  "AND deleted_at IS NULL"), {"ph": phone, "n": full_name}).first()
            if twin:
                raise RegistrationError(409, f"{full_name} is already registered with this phone number "
                                             f"(patient ID {twin[0]}). Enter that ID to add a new admission.")
        if existing is not None:
            dup = _find_duplicate_encounter(c, patient_nbr, enc, discharge_date)
            if dup:
                raise RegistrationError(409, f"This admission is already registered for patient {patient_nbr} "
                                             f"(encounter {dup}).")

        ts = security.now()
        by = actor.get("account_id") if actor else None
        if existing is None:
            patient_nbr = _next_id(c, "patients", "patient_nbr")
            c.execute(text("INSERT INTO patients (patient_nbr, race, gender, full_name, phone_number, "
                           "alternate_phone_number, created_at, created_by, updated_at, updated_by) VALUES "
                           "(:p, :race, :gender, :fn, :ph, :alt, :t, :by, :t, :by)"),
                      {"p": patient_nbr, "race": pat_fields.get("race"), "gender": pat_fields.get("gender"),
                       "fn": full_name, "ph": phone, "alt": alt, "t": ts, "by": by})
        else:
            sets, params = ["updated_at = :t", "updated_by = :by"], {"p": patient_nbr, "t": ts, "by": by}
            for col, val in (("phone_number", phone), ("alternate_phone_number", alt), ("full_name", full_name)):
                if val is not None:
                    sets.append(f"{col} = :{col}")
                    params[col] = val
            for col in ("race", "gender"):           # fill gaps; never overwrite recorded history
                if pat_fields.get(col) and existing[col] is None:
                    sets.append(f"{col} = :{col}")
                    params[col] = pat_fields[col]
            c.execute(text(f"UPDATE patients SET {', '.join(sets)} WHERE patient_nbr = :p"), params)

        encounter_id = _next_id(c, "encounters", "encounter_id")
        enc_row = {"encounter_id": encounter_id, "patient_nbr": patient_nbr, "readmit_30": None,
                   "readmitted": None, "split": "new", "created_at": ts, "created_by": by, **enc}
        miss = missing_mandatory({**enc_row, "medications": meds})
        lookups_missing = [k for k in LOOKUP_INT_COLS if k not in enc_row]
        if lookups_missing:     # encounters requires these (foreign keys) even for incomplete data
            raise RegistrationError(422, "Please choose: " + ", ".join(FIELD_LABELS[k] for k in sorted(lookups_missing)) + ".")
        cols = ", ".join(f"`{k}`" for k in enc_row)
        c.execute(text(f"INSERT INTO encounters ({cols}) VALUES ({', '.join(':' + k for k in enc_row)})"), enc_row)

        run_id = _run_id(c)
        base = {"prediction_id": encounter_id, "encounter_id": encounter_id, "run_id": run_id,
                "discharge_date": discharge_date, "day_rank": 0, "seq": _next_id(c, "predictions", "seq"),
                "simulated_contact": 0}
        # Patient/encounter attributes (age, sex, race, diagnosis group, destination, stays, medications,
        # outcome) are not copied onto the prediction: they are read from encounters/patients (migration 0003).
        model_inputs = None
        if not miss:
            scored = score_encounter(enc_row)
            model_inputs = scored["model_inputs"]
            _insert_prediction(c, {**base, "probability": scored["probability"],
                                   "predicted_class": scored["predicted_class"],
                                   "risk_tier": scored["risk_tier"], "status": "scored", "scored_at": ts,
                                   "reasons": json.dumps(scored["reasons"])})
            prediction = {"status": "scored", "probability": scored["probability"],
                          "risk_tier": scored["risk_tier"], "predicted_class": scored["predicted_class"],
                          "reasons": scored["reasons"], "model_version": scored["model_version"]}
        else:
            _insert_prediction(c, {**base, "probability": None, "predicted_class": None, "risk_tier": None,
                                   "status": "incomplete-data", "scored_at": None, "reasons": json.dumps([])})
            prediction = {"status": "incomplete-data", "missing_fields": [FIELD_LABELS.get(f, f) for f in miss]}

        audit.record(audit.PATIENT_CREATE, actor=actor, target_type="patient", target_id=patient_nbr,
                     detail={"encounter_id": encounter_id, "new_patient": existing is None}, ip=ip, conn=c)
        audit.record(audit.PREDICTION_RUN if not miss else audit.PREDICTION_INCOMPLETE,
                     actor=actor, target_type="encounter", target_id=encounter_id,
                     detail=({"risk_tier": prediction["risk_tier"], **(model_inputs or {})} if not miss
                             else {"missing": miss}), ip=ip, conn=c)

    return {"patient_nbr": patient_nbr, "encounter_id": encounter_id, "discharge_date": discharge_date,
            "new_patient": existing is None, "prediction": prediction,
            "model_inputs": {k: model_inputs[k] for k in ("n_meds_active", "n_meds_changed")} if model_inputs
            else (medication_features(meds) if meds else None)}


def score_encounter(enc_row: dict) -> dict:
    """Score one encounter row with the saved model through model_utils.preprocess,
    the same feature engineering used in training. Missing optional inputs stay
    missing (NaN) so the pipeline's own imputers handle them exactly as in training."""
    import model_utils as mu   # loads the .pkl once
    # Optional model inputs that were not given must still be present as missing values
    # so the pipeline's imputers treat them exactly like missing values in training.
    df = pd.DataFrame([{"medical_specialty": None, "diag_2": None, "diag_3": None, **enc_row}])
    features = mu.preprocess(df)
    s = mu.score(df).iloc[0]
    rr = {**{c: "No" for c in MEDICATION_DB_COLS}, **enc_row}
    rr = {**rr, **{m: rr[m.replace("-", "_")] for m in MEDICATION_COLUMNS}}
    rr.setdefault("A1Cresult", None)
    try:
        reason_list = reason_fn(rr)
    except Exception:            # reasons are explanatory only; never block a score
        reason_list = ["Scored by model"]
    f0 = features.iloc[0]
    return {"probability": float(s["probability"]), "predicted_class": int(s["predicted_class"]),
            "risk_tier": s["risk_tier"], "model_version": s["model_version"], "reasons": reason_list,
            "model_inputs": {"n_meds_active": int(f0["n_meds_active"]), "n_meds_changed": int(f0["n_meds_changed"]),
                             "total_previous_visits": int(f0["total_previous_visits"]),
                             "has_previous_admission": int(f0["has_previous_admission"])}}


def _insert_prediction(c, row):
    cols = ", ".join(f"`{k}`" for k in row)
    c.execute(text(f"INSERT INTO predictions ({cols}) VALUES ({', '.join(':' + k for k in row)})"), row)


def _find_duplicate_encounter(c, patient_nbr, enc, discharge_date):
    """Same patient + same admission signature + same actual discharge date = duplicate."""
    keys = ["admission_type_id", "admission_source_id", "discharge_disposition_id", "time_in_hospital", "diag_1"]
    if not all(k in enc for k in keys):
        return None
    cond = " AND ".join(f"e.{k} = :{k}" for k in keys)
    r = c.execute(text(f"SELECT e.encounter_id FROM encounters e JOIN predictions p ON p.encounter_id = e.encounter_id "
                       f"WHERE e.patient_nbr = :p AND e.split = 'new' AND e.deleted_at IS NULL "
                       f"AND p.discharge_date = :d AND {cond}"),
                  {"p": patient_nbr, "d": discharge_date, **{k: enc[k] for k in keys}}).first()
    return r[0] if r else None


def get_patient_row(patient_nbr):
    with engine.connect() as c:
        r = c.execute(text("SELECT * FROM patients WHERE patient_nbr = :p"), {"p": patient_nbr}).mappings().first()
    return dict(r) if r else None


def update_phone(patient_nbr, *, phone_number=None, alternate_phone_number=None,
                 full_name=None, actor=None, ip=None):
    row = get_patient_row(patient_nbr)
    if not row or row.get("deleted_at") is not None:
        raise RegistrationError(404, "Patient not found.")
    phone = alt = None
    try:
        if phone_number not in (None, ""):
            phone = phones.validate(phone_number)
        if alternate_phone_number not in (None, ""):
            alt = phones.validate(alternate_phone_number)
    except phones.PhoneError as e:
        raise RegistrationError(422, str(e))
    sets, params = ["updated_at = :t", "updated_by = :by"], {
        "p": patient_nbr, "t": security.now(), "by": actor.get("account_id") if actor else None}
    for col, val in (("phone_number", phone), ("alternate_phone_number", alt), ("full_name", full_name)):
        if val:
            sets.append(f"{col} = :{col}")
            params[col] = val
    with engine.begin() as c:
        c.execute(text(f"UPDATE patients SET {', '.join(sets)} WHERE patient_nbr = :p"), params)
    audit.record(audit.PHONE_UPDATE, actor=actor, target_type="patient", target_id=patient_nbr,
                 detail={"changed": [k for k, v in (("phone", phone), ("alt", alt), ("name", full_name)) if v]}, ip=ip)
    return get_patient_row(patient_nbr)
