"""Turns rows from MySQL back into what the model expects, and scores them.

The saved .pkl (from Random_forest.py) is a dict:
    {"model", "threshold", "tier_cutoffs", "actions"}
The model expects ENGINEERED features, so preprocess() repeats the feature
engineering from Random_forest.py / app.py. If you change it there, change it here.
"""
import os
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
load_dotenv(HERE / ".env")

MODEL_PATH = os.getenv("MODEL_PATH", "../random_forest_readmission.pkl")
if not Path(MODEL_PATH).is_absolute():
    MODEL_PATH = HERE / MODEL_PATH          # relative to this folder, not the cwd
MODEL_VERSION = os.getenv("MODEL_VERSION", "rf-v1")

saved = joblib.load(MODEL_PATH)
model = saved["model"]
THRESHOLD = float(saved["threshold"])
TIER_CUTOFFS = saved["tier_cutoffs"]
MODEL_COLUMNS = list(model.feature_names_in_)

MEDICATION_COLUMNS = [
    "metformin", "repaglinide", "nateglinide", "chlorpropamide", "glimepiride",
    "acetohexamide", "glipizide", "glyburide", "tolbutamide", "pioglitazone",
    "rosiglitazone", "acarbose", "miglitol", "troglitazone", "tolazamide",
    "examide", "citoglipton", "insulin", "glyburide-metformin",
    "glipizide-metformin", "glimepiride-pioglitazone",
    "metformin-rosiglitazone", "metformin-pioglitazone",
]


def icd9_group(code):
    if pd.isna(code):
        return "Unknown"
    code = str(code)
    if code[0] in ("V", "E"):
        return "Other"
    value = float(code)
    if 390 <= value <= 459 or value == 785:
        return "Circulatory"
    if 460 <= value <= 519 or value == 786:
        return "Respiratory"
    if 520 <= value <= 579 or value == 787:
        return "Digestive"
    if int(value) == 250:
        return "Diabetes"
    if 800 <= value <= 999:
        return "Injury"
    if 710 <= value <= 739:
        return "Musculoskeletal"
    if 580 <= value <= 629 or value == 788:
        return "Genitourinary"
    if 140 <= value <= 239:
        return "Neoplasms"
    return "Other"


MEDICATION_VALUES = ("No", "Steady", "Up", "Down")


def preprocess(raw: pd.DataFrame) -> pd.DataFrame:
    df = raw.copy().replace("?", np.nan)
    # Rows from MySQL / JSON carry missing values as Python None. Training read the CSV,
    # where they were NaN; the categorical SimpleImputer only recognises NaN, so None
    # would skip the "Unknown" category and change the encoding. Normalise to NaN.
    df = df.astype(object).where(df.notna(), np.nan)
    for col in ("time_in_hospital", "num_lab_procedures", "num_procedures", "num_medications",
                "number_outpatient", "number_emergency", "number_inpatient", "number_diagnoses"):
        if col in df:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    # undo the '-' -> '_' rename done when loading into MySQL
    df = df.rename(columns={c.replace("-", "_"): c for c in MEDICATION_COLUMNS})

    for col in ["diag_1", "diag_2", "diag_3"]:
        df[col + "_grp"] = df[col].map(icd9_group) if col in df else "Unknown"

    df["total_previous_visits"] = (
        df["number_outpatient"] + df["number_emergency"] + df["number_inpatient"]
    )
    df["has_previous_admission"] = (df["number_inpatient"] > 0).astype(int)

    for med in MEDICATION_COLUMNS:
        if med not in df:
            df[med] = "No"
        df[med] = df[med].fillna("No")
        bad = set(df[med].unique()) - set(MEDICATION_VALUES)
        if bad:
            raise ValueError(f"{med} must be one of {MEDICATION_VALUES}, got {sorted(map(str, bad))}")
    df["n_meds_changed"] = df[MEDICATION_COLUMNS].isin(["Up", "Down"]).sum(axis=1)
    df["n_meds_active"] = (df[MEDICATION_COLUMNS] != "No").sum(axis=1)

    for col in ["admission_type_id", "admission_source_id", "discharge_disposition_id"]:
        df[col] = df[col].astype(str)

    missing = [c for c in MODEL_COLUMNS if c not in df]
    if missing:
        raise ValueError(f"Missing required fields: {missing}")
    return df[MODEL_COLUMNS]


def tier(p: float) -> str:
    if p >= TIER_CUTOFFS["high"]:
        return "High"
    if p >= TIER_CUTOFFS["medium"]:
        return "Medium"
    return "Low"


def score(df: pd.DataFrame) -> pd.DataFrame:
    probs = model.predict_proba(preprocess(df))[:, 1]
    return pd.DataFrame({
        "encounter_id": df["encounter_id"].values,
        "probability": probs.round(4),
        "predicted_class": (probs >= THRESHOLD).astype(int),
        "risk_tier": [tier(p) for p in probs],
        "model_version": MODEL_VERSION,
    })
