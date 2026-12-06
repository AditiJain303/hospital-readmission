"""Build the frontend's mock JSON from the real model and the held-out test set.

Run from the project root:
    python frontend/tools/build_mocks.py

It repeats the train/test split from Random_forest.py (StratifiedGroupKFold,
5 folds, random_state=42), scores ONLY the test encounters with the saved
model, and spreads them over simulated discharge days of ~300 patients.
Readmission outcomes and risk scores are real; dates and follow-up activity
are simulated (the dataset has neither).
"""
import json
import sys
from datetime import date, timedelta
from itertools import combinations
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import StratifiedGroupKFold

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "frontend" / "mock"
OUT.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(ROOT / "mysql_connect"))
from model_utils import (MEDICATION_COLUMNS, MODEL_VERSION, THRESHOLD,  # noqa: E402
                         TIER_CUTOFFS, icd9_group, model, preprocess)

SIM_TODAY = date(2026, 12, 7)
PER_DAY = 300
DETAIL_DAYS = 7
rng = np.random.default_rng(2026)

# --- Labels -----------------------------------------------------------------
ADM_TYPE = {1: "Emergency", 2: "Urgent", 3: "Elective", 4: "Newborn", 5: "Not available",
            6: "Not recorded", 7: "Trauma centre", 8: "Not recorded"}
ADM_SOURCE = {1: "Physician referral", 2: "Clinic referral", 3: "HMO referral",
              4: "Transfer from a hospital", 5: "Transfer from a skilled nursing facility",
              6: "Transfer from another health facility", 7: "Emergency department",
              8: "Court or law enforcement", 9: "Not available", 17: "Not recorded",
              20: "Not recorded", 22: "Transfer from hospital inpatient unit",
              25: "Transfer from ambulatory surgery centre"}
DEST = {1: "Home", 2: "Short-term hospital", 3: "Skilled nursing facility",
        4: "Intermediate care facility", 5: "Other inpatient care", 6: "Home with home health",
        7: "Left against medical advice", 8: "Home with IV provider", 9: "Admitted as inpatient",
        10: "Neonatal aftercare", 12: "Still a patient / outpatient", 13: "Hospice (home)",
        14: "Hospice (facility)", 15: "Swing bed", 16: "Outpatient services elsewhere",
        17: "Outpatient services here", 18: "Not recorded", 22: "Rehabilitation facility",
        23: "Long-term care hospital", 24: "Medicaid nursing facility", 25: "Not recorded",
        27: "Federal health facility", 28: "Psychiatric hospital"}
MED_LABEL = {m: m.replace("-", " / ").capitalize() for m in MEDICATION_COLUMNS}


def lab(d, k):
    return d.get(int(k), f"Code {k}")


# --- Data and split (identical to Random_forest.py) -------------------------
df = pd.read_csv(ROOT / "diabetic_data.csv", na_values="?", low_memory=False)
df = df[~df["discharge_disposition_id"].isin([11, 19, 20, 21])].reset_index(drop=True)
df["target"] = (df["readmitted"] == "<30").astype(int)
_, test_idx = next(StratifiedGroupKFold(n_splits=5, shuffle=True, random_state=42)
                   .split(df, df["target"], groups=df["patient_nbr"]))
test = df.iloc[test_idx].copy()
test["p"] = model.predict_proba(preprocess(test))[:, 1]
test["tier"] = np.where(test["p"] >= TIER_CUTOFFS["high"], "High",
                        np.where(test["p"] >= TIER_CUTOFFS["medium"], "Medium", "Low"))
test["pred"] = (test["p"] >= THRESHOLD).astype(int)
test["dg"] = test["diag_1"].map(icd9_group)
test["dest"] = test["discharge_disposition_id"].map(lambda k: lab(DEST, k))
test["atype"] = test["admission_type_id"].map(lambda k: lab(ADM_TYPE, k))
test["race"] = test["race"].fillna("Not recorded")
test["n_meds_active"] = (test[MEDICATION_COLUMNS].fillna("No") != "No").sum(axis=1)

# Simulated discharge days: shuffle, chunk into ~300, last day = SIM_TODAY
test = test.sample(frac=1, random_state=7).reset_index(drop=True)
n_days = len(test) // PER_DAY
test = test.iloc[: n_days * PER_DAY].copy()
test["day"] = np.repeat(np.arange(n_days), PER_DAY)
day_dates = [(SIM_TODAY - timedelta(days=n_days - 1 - i)).isoformat() for i in range(n_days)]
test["date"] = test["day"].map(lambda i: day_dates[i])

# Simulated follow-up contact for past days (not today)
past = test["date"] < SIM_TODAY.isoformat()
u = rng.random(len(test))
test["fu"] = np.where(past & (((test["tier"] == "High") & (u < 0.78)) |
                              ((test["tier"] == "Medium") & (u < 0.35))), 1, 0)


# --- Reasons ("Why this patient") --------------------------------------------
def reasons(r):
    c = []
    n = int(r["number_inpatient"])
    if n:
        c.append((3 + n, f"{n} inpatient stay{'s' if n > 1 else ''} in the past year"))
    n = int(r["number_emergency"])
    if n:
        c.append((2 + 0.5 * n, f"{n} emergency visit{'s' if n > 1 else ''} in the past year"))
    dd = int(r["discharge_disposition_id"])
    dest_txt = {3: (3, "Discharged to a skilled nursing facility"),
                22: (2.5, "Discharged to a rehabilitation facility"),
                2: (2.5, "Transferred to another short-term hospital"),
                5: (2.4, "Transferred to another inpatient care facility"),
                6: (2, "Discharged home with home health service"),
                23: (2.5, "Discharged to a long-term care hospital"),
                7: (2.2, "Left hospital against medical advice")}
    if dd in dest_txt:
        c.append(dest_txt[dd])
    if r["insulin"] == "Up":
        c.append((2, "Insulin dose increased"))
    downs = [MED_LABEL[m] for m in MEDICATION_COLUMNS if r[m] == "Down"]
    if downs:
        c.append((1.5, f"{downs[0]} dose decreased"))
    los = int(r["time_in_hospital"])
    if los >= 7:
        c.append((1.8, f"{los}-day hospital stay"))
    code = str(r["diag_1"])
    if code.startswith("428"):
        c.append((2.2, "Admitted for heart failure"))
    elif code[:3] in ("584", "585", "586"):
        c.append((2.2, "Admitted for kidney failure"))
    if int(r["number_diagnoses"]) >= 9:
        c.append((1.4, f"{int(r['number_diagnoses'])} diagnoses recorded"))
    if int(r["num_medications"]) >= 25:
        c.append((1.1, f"{int(r['num_medications'])} medications during the stay"))
    if r["age"] in ("[80-90)", "[90-100)"):
        c.append((1.0, "Aged 80 or over"))
    if r["A1Cresult"] == ">8":
        c.append((1.0, "A1C above 8%"))
    c.sort(key=lambda x: -x[0])
    out = [t for _, t in c[:3]]
    return out or ["No major recorded risk factors"]


def detail(r):
    meds = [{"name": MED_LABEL[m], "status": r[m]} for m in MEDICATION_COLUMNS
            if isinstance(r[m], str) and r[m] != "No"]
    return {
        "encounter_id": int(r["encounter_id"]), "prediction_id": int(r["encounter_id"]),
        "patient_id": int(r["patient_nbr"]), "discharge_date": r["date"],
        "age_band": r["age"], "sex": r["gender"], "race": r["race"],
        "probability": round(float(r["p"]), 4), "tier": r["tier"], "reasons": reasons(r),
        "admission": {"length_of_stay": int(r["time_in_hospital"]),
                      "admission_type": lab(ADM_TYPE, r["admission_type_id"]),
                      "admission_source": lab(ADM_SOURCE, r["admission_source_id"]),
                      "discharge_destination": r["dest"],
                      "lab_procedures": int(r["num_lab_procedures"]),
                      "procedures": int(r["num_procedures"]),
                      "medications_count": int(r["num_medications"]),
                      "diagnoses_count": int(r["number_diagnoses"])},
        "diagnoses": [{"position": i + 1, "code": None if pd.isna(r[f"diag_{i+1}"]) else str(r[f"diag_{i+1}"]),
                       "group": icd9_group(r[f"diag_{i+1}"])} for i in range(3)],
        "medications": meds,
        "labs": {"a1c": None if pd.isna(r["A1Cresult"]) else r["A1Cresult"],
                 "max_glucose": None if pd.isna(r["max_glu_serum"]) else r["max_glu_serum"]},
        "prior_visits": {"inpatient": int(r["number_inpatient"]),
                         "emergency": int(r["number_emergency"]),
                         "outpatient": int(r["number_outpatient"])},
        "outcome_known": r["date"] < SIM_TODAY.isoformat(),
        "readmitted_30d": bool(r["target"]) if r["date"] < SIM_TODAY.isoformat() else None,
    }


def dump(name, obj):
    (OUT / name).write_text(json.dumps(obj, separators=(",", ":")), encoding="utf-8")
    print(f"  {name:28s} {(OUT / name).stat().st_size / 1024:8.0f} KB")


print("Writing mocks to", OUT)

# Worklist (last DETAIL_DAYS days) + encounter details
detail_days = day_dates[-DETAIL_DAYS:]
wl_rows = test[test["date"].isin(detail_days)]
missed_rows = test[(test["tier"] == "Low") & (test["target"] == 1)]
detail_rows = pd.concat([wl_rows, missed_rows]).drop_duplicates("encounter_id")
encounters = {str(int(r["encounter_id"])): detail(r) for _, r in detail_rows.iterrows()}
dump("encounters.json", encounters)

worklist = {}
for d in detail_days:
    day = wl_rows[wl_rows["date"] == d].sort_values("p", ascending=False)
    worklist[d] = [{"encounter_id": int(r["encounter_id"]), "prediction_id": int(r["encounter_id"]),
                    "age_band": r["age"], "sex": r["gender"], "diag_group": r["dg"],
                    "probability": round(float(r["p"]), 4), "tier": r["tier"],
                    "top_reason": encounters[str(int(r["encounter_id"]))]["reasons"][0]}
                   for _, r in day.iterrows()]
dump("worklist.json", worklist)

# Earlier encounters for those patients (whole dataset, lower encounter_id = earlier)
pids = set(detail_rows["patient_nbr"].astype(int))
hist = df[df["patient_nbr"].isin(pids)].sort_values("encounter_id")
patients = {}
for pid, g in hist.groupby("patient_nbr"):
    patients[str(int(pid))] = [{"encounter_id": int(r["encounter_id"]),
                                "length_of_stay": int(r["time_in_hospital"]),
                                "diag_group": icd9_group(r["diag_1"]),
                                "discharge_destination": lab(DEST, r["discharge_disposition_id"]),
                                "readmitted": {"<30": "Within 30 days", ">30": "After 30 days",
                                               "NO": "No readmission recorded"}[r["readmitted"]]}
                               for _, r in g.iterrows()]
dump("patients.json", patients)

# Compact analytic records (all test encounters), dictionary-encoded
cols = {"id": "encounter_id", "date": "date", "age": "age", "sex": "gender", "race": "race",
        "atype": "atype", "dg": "dg", "dest": "dest", "inp": "number_inpatient",
        "los": "time_in_hospital", "meds": "n_meds_active", "y": "target", "tier": "tier", "fu": "fu"}
dicts, data = {}, {}
for k, c in cols.items():
    s = test[c]
    if s.dtype == object:
        vals = sorted(s.unique().tolist())
        dicts[k] = vals
        idx = {v: i for i, v in enumerate(vals)}
        data[k] = [idx[v] for v in s]
    else:
        data[k] = [int(v) for v in s]
data["p"] = [round(float(v), 4) for v in test["p"]]
dump("records.json", {"dicts": dicts, "columns": data,
                      "note": "Test-set encounters. Scores and outcomes are real; dates and follow-up (fu) are simulated."})

# Subgroups
overall_recall = float(test.loc[test.target == 1, "pred"].mean())


def metrics(g):
    y, pr, p = g["target"], g["pred"], g["p"]
    tp = int(((pr == 1) & (y == 1)).sum())
    pos, predpos = int(y.sum()), int(pr.sum())
    return {"n": int(len(g)), "readmission_rate": round(float(y.mean()), 4),
            "recall": round(tp / pos, 4) if pos else None,
            "precision": round(tp / predpos, 4) if predpos else None,
            "fnr": round(1 - tp / pos, 4) if pos else None,
            "roc_auc": round(float(roc_auc_score(y, p)), 4) if 0 < pos < len(g) else None}


subgroups = {"overall": metrics(test), "groups": {}}
for key, col in {"age": "age", "sex": "gender", "race": "race",
                 "admission_type": "atype", "diagnosis": "dg"}.items():
    subgroups["groups"][key] = sorted([{"group": str(v), **metrics(g)} for v, g in test.groupby(col)],
                                      key=lambda x: x["group"])
dump("subgroups.json", subgroups)

# Diagnosis combinations
def combo(r):
    gs = sorted({icd9_group(r[f"diag_{i}"]) for i in (1, 2, 3)} - {"Unknown"})
    return " + ".join(gs) if gs else "Not recorded"


test["combo"] = test.apply(combo, axis=1)
rate = test["target"].mean()
combos = [{"combination": k, "n": int(len(g)), "readmission_rate": round(float(g.target.mean()), 4),
           "lift": round(float(g.target.mean() / rate), 2), "avg_risk": round(float(g.p.mean()), 4)}
          for k, g in test.groupby("combo") if len(g) >= 20]
dump("diagnosis-combos.json", sorted(combos, key=lambda x: -x["n"]))

# High-risk profiles
high = test[test.tier == "High"].copy()
high["inp_b"] = high["number_inpatient"].map(lambda n: "No prior stays" if n == 0 else
                                             ("1 prior stay" if n == 1 else "2+ prior stays"))
prof = (high.groupby(["age", "dg", "inp_b"])
        .agg(n=("target", "size"), rate=("target", "mean")).reset_index()
        .sort_values("n", ascending=False).head(10))
dump("profiles.json", [{"age_band": r.age, "diag_group": r.dg, "prior_inpatient": r.inp_b,
                        "n": int(r.n), "share_of_high": round(r.n / len(high), 4),
                        "readmission_rate": round(float(r.rate), 4)} for r in prof.itertuples()])

# Global feature importance, folded back to original columns
pre, clf = model.named_steps["preprocessor"], model.named_steps["classifier"]
names = pre.get_feature_names_out()
cat_cols = [c for c in model.feature_names_in_ if c in pre.transformers_[1][2]]
agg = {}
for n, imp in zip(names, clf.feature_importances_):
    kind, rest = n.split("__", 1)
    base = rest if kind == "num" else max((c for c in cat_cols if rest.startswith(c + "_") or rest == c), key=len)
    agg[base] = agg.get(base, 0) + float(imp)
NICE = {"number_inpatient": "Prior inpatient stays", "discharge_disposition_id": "Discharge destination",
        "num_lab_procedures": "Lab procedures during stay", "num_medications": "Medications during stay",
        "time_in_hospital": "Length of stay", "total_previous_visits": "Total prior visits",
        "number_diagnoses": "Number of diagnoses", "age": "Age band", "num_procedures": "Procedures during stay",
        "admission_source_id": "Admission source", "admission_type_id": "Admission type",
        "medical_specialty": "Admitting specialty", "number_emergency": "Prior emergency visits",
        "number_outpatient": "Prior outpatient visits", "diag_1_grp": "Primary diagnosis group",
        "diag_2_grp": "Secondary diagnosis group", "diag_3_grp": "Additional diagnosis group",
        "n_meds_active": "Diabetes medications prescribed", "n_meds_changed": "Diabetes medications changed",
        "has_previous_admission": "Any prior inpatient stay"}
factors = sorted([{"feature": NICE.get(k, k), "importance": round(v, 4)} for k, v in agg.items()],
                 key=lambda x: -x["importance"])
dump("factors.json", {"method": "Mean decrease in impurity, summed over one-hot columns", "factors": factors[:15]})

# Model info
dump("model-info.json", {"model_version": MODEL_VERSION, "roc_auc": round(float(roc_auc_score(test.target, test.p)), 2),
                         "threshold": THRESHOLD, "tier_cutoffs": TIER_CUTOFFS,
                         "overall_recall": round(overall_recall, 4), "n_test": int(len(test)),
                         "sim_today": SIM_TODAY.isoformat(), "first_date": day_dates[0]})

# Staff
dump("staff.json", [
    {"id": "s01", "name": "A. Mensah", "role": "Nurse coordinator"},
    {"id": "s02", "name": "L. Ferreira", "role": "Nurse coordinator"},
    {"id": "s03", "name": "K. Iyer", "role": "Clinical pharmacist"},
    {"id": "s04", "name": "D. Novak", "role": "Diabetes specialist nurse"},
    {"id": "s05", "name": "M. Haddad", "role": "Community health worker"},
    {"id": "s06", "name": "Unassigned", "role": ""}])

# Seed follow-ups: High-tier patients from the two previous days
seed, fid = [], 1
for back, d in enumerate(detail_days[-3:-1][::-1], start=1):
    for r in worklist[d][:8]:
        if r["tier"] != "High":
            continue
        created = (SIM_TODAY - timedelta(days=back)).isoformat()
        due = (SIM_TODAY - timedelta(days=back) + timedelta(days=2)).isoformat()
        status = ["assigned", "in_progress", "done", "assigned"][fid % 4]
        events = [{"event_type": "Created", "note": "", "staff_id": "s01", "at": f"{created}T09:{10 + fid:02d}:00"}]
        if status != "assigned":
            events.append({"event_type": "Attempted", "note": "No answer, voicemail left",
                           "staff_id": "s01", "at": f"{created}T14:{fid:02d}:00"})
        if status == "done":
            events.append({"event_type": "Reached", "note": "Medication list reviewed by phone",
                           "staff_id": "s01", "at": f"{due}T10:{fid:02d}:00"})
            events.append({"event_type": "Closed", "note": "", "staff_id": "s01", "at": f"{due}T10:{fid + 5:02d}:00"})
        seed.append({"id": f"f{fid:03d}", "prediction_id": r["prediction_id"], "encounter_id": r["encounter_id"],
                     "action_type": "Nurse call within 48 h + pharmacist medication review",
                     "assigned_to": ["s01", "s02", "s03"][fid % 3], "override_reason": None,
                     "status": status, "created_at": f"{created}T09:{10 + fid:02d}:00",
                     "due_at": f"{due}T17:00:00", "events": events[::-1]})
        fid += 1
dump("followups.json", seed)
print(f"Done: {n_days} simulated days, {len(test)} test encounters, ROC-AUC "
      f"{roc_auc_score(test.target, test.p):.3f}, overall recall {overall_recall:.3f}")
