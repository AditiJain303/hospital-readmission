"""Builds every table the app needs from the CSV + saved model.
Same split, scoring, simulated dates and metrics as frontend/tools/build_mocks.py,
so the live app shows the same numbers as mock mode."""
import json
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import StratifiedGroupKFold

from .labels import ADM_TYPE, DEST, MEDICATION_COLUMNS, icd9_group, lab, reasons

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

SIM_TODAY = date(2026, 11, 27)
PER_DAY = 300
EXPIRED_IDS = [11, 19, 20, 21]

STAFF = [
    {"staff_id": "s01", "name": "A. Mensah", "role": "Nurse coordinator"},
    {"staff_id": "s02", "name": "L. Ferreira", "role": "Nurse coordinator"},
    {"staff_id": "s03", "name": "K. Iyer", "role": "Clinical pharmacist"},
    {"staff_id": "s04", "name": "D. Novak", "role": "Diabetes specialist nurse"},
    {"staff_id": "s05", "name": "M. Haddad", "role": "Community health worker"},
    {"staff_id": "s06", "name": "Unassigned", "role": ""},
]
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


def read_lookups(path):
    """IDS_mapping.csv holds three small tables separated by blank lines."""
    frames, block = {}, []
    for line in list(open(path, encoding="utf-8")) + [","]:
        line = line.strip()
        if line.strip(",") == "":
            if block:
                key = block[0].split(",")[0]
                rows = [b.split(",", 1) for b in block[1:]]
                frames[key[:-3]] = pd.DataFrame(
                    [{key: int(a), "description": (d or "NULL").strip('"')} for a, d in rows if a.strip()])
            block = []
        else:
            block.append(line)
    return frames


def build(csv_path):
    from model_utils import MODEL_VERSION, THRESHOLD, TIER_CUTOFFS, model, preprocess  # loads the .pkl

    rng = np.random.default_rng(2026)
    df = pd.read_csv(csv_path, na_values="?", low_memory=False)
    df = df[~df["discharge_disposition_id"].isin(EXPIRED_IDS)].reset_index(drop=True)
    df["target"] = (df["readmitted"] == "<30").astype(int)
    _, test_idx = next(StratifiedGroupKFold(n_splits=5, shuffle=True, random_state=42)
                       .split(df, df["target"], groups=df["patient_nbr"]))
    df["split"] = "train"
    df.loc[test_idx, "split"] = "test"

    test = df.iloc[test_idx].copy()
    print(f"Scoring {len(test):,} test encounters with the model...")
    test["p"] = model.predict_proba(preprocess(test))[:, 1]
    test["tier"] = np.where(test["p"] >= TIER_CUTOFFS["high"], "High",
                            np.where(test["p"] >= TIER_CUTOFFS["medium"], "Medium", "Low"))
    test["pred"] = (test["p"] >= THRESHOLD).astype(int)
    test["dg"] = test["diag_1"].map(icd9_group)
    test["dest"] = test["discharge_disposition_id"].map(lambda k: lab(DEST, k))
    test["atype"] = test["admission_type_id"].map(lambda k: lab(ADM_TYPE, k))
    test["race_label"] = test["race"].fillna("Not recorded")
    test["n_meds_active"] = (test[MEDICATION_COLUMNS].fillna("No") != "No").sum(axis=1)

    # Simulated discharge days (~300/day, last day = SIM_TODAY)
    test = test.sample(frac=1, random_state=7).reset_index(drop=True)
    n_days = len(test) // PER_DAY
    test = test.iloc[: n_days * PER_DAY].copy()
    test["day"] = np.repeat(np.arange(n_days), PER_DAY)
    day_dates = [(SIM_TODAY - timedelta(days=n_days - 1 - i)).isoformat() for i in range(n_days)]
    test["date"] = test["day"].map(lambda i: day_dates[i])
    past = test["date"] < SIM_TODAY.isoformat()
    u = rng.random(len(test))
    test["fu"] = np.where(past & (((test["tier"] == "High") & (u < 0.78)) |
                                  ((test["tier"] == "Medium") & (u < 0.35))), 1, 0)
    # encounters dropped by the day chunking stay as 'train'-like history only
    df.loc[~df["encounter_id"].isin(test["encounter_id"]) & (df["split"] == "test"), "split"] = "unused"

    # Rank within each day exactly as the mock worklist did (sort by probability, descending)
    test["day_rank"] = 0
    for d in day_dates:
        idx = test[test["date"] == d].sort_values("p", ascending=False).index
        test.loc[idx, "day_rank"] = np.arange(1, len(idx) + 1)
    # Global order used by the analytics pages (same row order as the mock records)
    test["seq"] = np.arange(len(test))

    print("Writing reasons...")
    test["reasons"] = [json.dumps(reasons(r)) for _, r in test.iterrows()]

    out = {}
    # patients (one row per patient; race/gender are patient attributes) + lookup tables
    out["patients"] = (df.sort_values("encounter_id").groupby("patient_nbr", as_index=False)
                       .first()[["patient_nbr", "race", "gender"]])
    out.update(read_lookups(ROOT / "IDS_mapping.csv"))
    # encounters (all, raw)
    enc = df.drop(columns=["target", "race", "gender"]).rename(
        columns={m: m.replace("-", "_") for m in MEDICATION_COLUMNS})
    enc["readmit_30"] = df["target"]
    out["encounters"] = enc

    auc = float(roc_auc_score(test.target, test.p))
    overall_recall = float(test.loc[test.target == 1, "pred"].mean())
    rate = float(test["target"].mean())
    out["analysis_runs"] = pd.DataFrame([{
        "run_id": 1, "model_version": MODEL_VERSION, "roc_auc": auc, "threshold": THRESHOLD,
        "tier_medium": TIER_CUTOFFS["medium"], "tier_high": TIER_CUTOFFS["high"],
        "overall_recall": overall_recall, "n_test": len(test), "sim_today": SIM_TODAY.isoformat(),
        "first_date": day_dates[0], "daily_discharges": PER_DAY, "readmission_rate": rate,
        "created_at": pd.Timestamp.now().strftime("%Y-%m-%dT%H:%M:%S")}])

    out["predictions"] = pd.DataFrame({
        "prediction_id": test["encounter_id"].astype("int64"), "encounter_id": test["encounter_id"].astype("int64"),
        "run_id": 1, "probability": test["p"], "day_rank": test["day_rank"], "seq": test["seq"], "predicted_class": test["pred"],
        "risk_tier": test["tier"], "discharge_date": test["date"], "simulated_contact": test["fu"],
        "reasons": test["reasons"]})   # patient/encounter attributes stay in encounters/patients

    # Subgroup metrics
    def metrics(g):
        y, pr, p = g["target"], g["pred"], g["p"]
        tp = int(((pr == 1) & (y == 1)).sum())
        pos, predpos = int(y.sum()), int(pr.sum())
        return {"n": int(len(g)), "readmission_rate": round(float(y.mean()), 4),
                "recall": round(tp / pos, 4) if pos else None,
                "precision": round(tp / predpos, 4) if predpos else None,
                "fnr": round(1 - tp / pos, 4) if pos else None,
                "roc_auc": round(float(roc_auc_score(y, p)), 4) if 0 < pos < len(g) else None}
    rows = [{"group_type": "overall", "group_value": "All", **metrics(test)}]
    for key, col in {"age": "age", "sex": "gender", "race": "race_label",
                     "admission_type": "atype", "diagnosis": "dg"}.items():
        rows += [{"group_type": key, "group_value": str(v), **metrics(g)} for v, g in test.groupby(col)]
    out["subgroup_metrics"] = pd.DataFrame(rows)

    # Diagnosis combinations
    def combo(r):
        gs = sorted({icd9_group(r[f"diag_{i}"]) for i in (1, 2, 3)} - {"Unknown"})
        return " + ".join(gs) if gs else "Not recorded"
    test["combo"] = test.apply(combo, axis=1)
    out["diagnosis_combos"] = pd.DataFrame(
        [{"combination": k, "n": int(len(g)), "readmission_rate": round(float(g.target.mean()), 4),
          "lift": round(float(g.target.mean() / rate), 2), "avg_risk": round(float(g.p.mean()), 4)}
         for k, g in test.groupby("combo") if len(g) >= 20])

    # High-risk profiles
    high = test[test.tier == "High"].copy()
    high["inp_b"] = high["number_inpatient"].map(lambda n: "No prior stays" if n == 0 else
                                                 ("1 prior stay" if n == 1 else "2+ prior stays"))
    prof = (high.groupby(["age", "dg", "inp_b"]).agg(n=("target", "size"), rate=("target", "mean"))
            .reset_index().sort_values("n", ascending=False).head(10))
    out["high_risk_profiles"] = pd.DataFrame(
        [{"age_band": r.age, "diag_group": r.dg, "prior_inpatient": r.inp_b, "n": int(r.n),
          "share_of_high": round(r.n / len(high), 4), "readmission_rate": round(float(r.rate), 4)}
         for r in prof.itertuples()])

    # Global feature importance, folded back to original columns
    pre, clf = model.named_steps["preprocessor"], model.named_steps["classifier"]
    cat_cols = [c for c in model.feature_names_in_ if c in pre.transformers_[1][2]]
    agg = {}
    for n, imp in zip(pre.get_feature_names_out(), clf.feature_importances_):
        kind, rest = n.split("__", 1)
        base = rest if kind == "num" else max((c for c in cat_cols if rest.startswith(c + "_") or rest == c), key=len)
        agg[base] = agg.get(base, 0) + float(imp)
    fi = sorted([(NICE.get(k, k), round(v, 4)) for k, v in agg.items()], key=lambda x: -x[1])[:15]
    out["feature_importance"] = pd.DataFrame([{"rank": i + 1, "feature": f, "importance": v}
                                              for i, (f, v) in enumerate(fi)])

    out["staff"] = pd.DataFrame(STAFF)

    # Demo follow-ups: High-tier patients from the two previous days (as in mock mode)
    fus, evs, fid = [], [], 1
    for back, d in enumerate(day_dates[-3:-1][::-1], start=1):
        day = test[test["date"] == d].sort_values("p", ascending=False).head(8)
        for _, r in day.iterrows():
            if r["tier"] != "High":
                continue
            created = (SIM_TODAY - timedelta(days=back)).isoformat()
            due = (SIM_TODAY - timedelta(days=back) + timedelta(days=2)).isoformat()
            status = ["assigned", "in_progress", "done", "assigned"][fid % 4]
            f_id = f"f{fid:03d}"
            ev = [("Created", "", f"{created}T09:{10 + fid:02d}:00")]
            if status != "assigned":
                ev.append(("Attempted", "No answer, voicemail left", f"{created}T14:{fid:02d}:00"))
            if status == "done":
                ev.append(("Reached", "Medication list reviewed by phone", f"{due}T10:{fid:02d}:00"))
                ev.append(("Closed", "", f"{due}T10:{fid + 5:02d}:00"))
            fus.append({"followup_id": f_id, "prediction_id": int(r["encounter_id"]),
                        "encounter_id": int(r["encounter_id"]),
                        "action_type": "Nurse call within 48 h + pharmacist medication review",
                        "assigned_to": ["s01", "s02", "s03"][fid % 3], "override_reason": None,
                        "status": status, "created_at": f"{created}T09:{10 + fid:02d}:00",
                        "due_at": f"{due}T17:00:00"})
            evs += [{"followup_id": f_id, "event_type": t, "note": n, "staff_id": "s01", "at": a} for t, n, a in ev]
            fid += 1
    out["followups"] = pd.DataFrame(fus)
    out["followup_events"] = pd.DataFrame(evs)

    print(f"Done: {n_days} simulated days, {len(test):,} test encounters, "
          f"ROC-AUC {auc:.3f}, overall recall {overall_recall:.3f}")
    return out
