"""Readable labels and the rule-based "Why this patient" reasons.
Copied from frontend/tools/build_mocks.py so the live app matches mock mode."""
import pandas as pd

MEDICATION_COLUMNS = [
    "metformin", "repaglinide", "nateglinide", "chlorpropamide", "glimepiride",
    "acetohexamide", "glipizide", "glyburide", "tolbutamide", "pioglitazone",
    "rosiglitazone", "acarbose", "miglitol", "troglitazone", "tolazamide",
    "examide", "citoglipton", "insulin", "glyburide-metformin",
    "glipizide-metformin", "glimepiride-pioglitazone",
    "metformin-rosiglitazone", "metformin-pioglitazone",
]
DB_TO_CSV = {m.replace("-", "_"): m for m in MEDICATION_COLUMNS}   # MySQL names -> CSV names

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
READMITTED_TEXT = {"<30": "Within 30 days", ">30": "After 30 days", "NO": "No readmission recorded"}


def lab(d, k):
    return d.get(int(k), f"Code {k}")


def icd9_group(code):
    if code is None or (isinstance(code, float) and pd.isna(code)) or code == "":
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


def _isna(v):
    return v is None or (isinstance(v, float) and pd.isna(v))


def reasons(r):
    """Up to 3 plain-language risk reasons from simple rules (not the model's own explanation)."""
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
    code = "" if _isna(r["diag_1"]) else str(r["diag_1"])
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
