"""Extend the historical demo timeline using the 75 held-out encounters that were never scored.

Why: pipeline.py spread the held-out (test) encounters over 66 simulated days of 300,
ending on analysis_runs.sim_today (27 Nov 2026). 19,875 does not divide by 300, so 75
held-out encounters were left over (encounters.split = 'unused') with no prediction.
This script scores exactly those 75 with the saved model and gives them simulated
discharge dates on the days after the original timeline.

What it does, in one transaction:
  1. INSERTs one `predictions` row per unused encounter that has no prediction yet,
     built exactly as pipeline.py builds them (same model, threshold, tiers, reasons).
  2. Moves analysis_runs.sim_today to the last new simulated day, so the app still
     labels these rows "simulated date". The evaluation metrics (n_test, ROC-AUC,
     recall) are NOT changed: they describe the original 19,800-row test set.
  3. Writes one audit_log entry.

What it never does: retrain or change the model, touch existing predictions,
encounters, patients, follow-ups, staff or audit rows, or invent patients/outcomes.

Idempotent: encounters that already have a prediction are skipped (and the UNIQUE key
on predictions.encounter_id blocks duplicates), so a second run inserts nothing.

    python -m backend.backup_db --label pre_demo_extension    # first
    python -m backend.extend_demo
"""
import json
import sys
from datetime import date, timedelta

import numpy as np
import pandas as pd
from sqlalchemy import text

from . import audit, clock
from .db import engine
from .labels import reasons
from .settings import ROOT

FIRST_DAY = date(2026, 11, 28)     # day after the original timeline (old sim_today 2026-11-27)
LAST_DAY = date(2026, 12, 7)       # evaluation day
CSV = ROOT / "diabetic_data.csv"


def main():
    sys.path.insert(0, str(ROOT / "backend"))
    from model_utils import THRESHOLD, model, preprocess, tier   # loads the saved .pkl (read only)

    with engine.begin() as c:
        ids = [r[0] for r in c.execute(text(
            "SELECT e.encounter_id FROM encounters e LEFT JOIN predictions p ON p.encounter_id = e.encounter_id "
            "WHERE e.split = 'unused' AND e.deleted_at IS NULL AND p.prediction_id IS NULL "
            "ORDER BY e.encounter_id"))]
        if not ids:
            print("Nothing to do: every held-out encounter already has a prediction.")
            return

        # Same raw input and scoring as pipeline.py
        df = pd.read_csv(CSV, na_values="?", low_memory=False)
        df = df[df["encounter_id"].isin(ids)].sort_values("encounter_id").reset_index(drop=True)
        p = model.predict_proba(preprocess(df))[:, 1]

        # Spread evenly over the new days, in encounter_id order (deterministic)
        days = [(FIRST_DAY + timedelta(days=i)).isoformat() for i in range((LAST_DAY - FIRST_DAY).days + 1)]
        per_day = [len(chunk) for chunk in np.array_split(np.arange(len(df)), len(days))]   # 8,8,8,8,8,7,7,7,7,7
        df["date"] = [d for d, n in zip(days, per_day) for _ in range(n)]
        df["p"] = p
        df["day_rank"] = df.groupby("date")["p"].rank(method="first", ascending=False).astype(int)

        run = c.execute(text("SELECT run_id, sim_today FROM analysis_runs ORDER BY run_id LIMIT 1")).mappings().one()
        seq0 = c.execute(text("SELECT COALESCE(MAX(seq), -1) FROM predictions")).scalar() + 1
        now = clock.now_iso().replace("T", " ")
        rows = [{"pid": int(r.encounter_id), "run": run["run_id"], "prob": float(r.p),
                 "cls": int(r.p >= THRESHOLD), "tier": tier(r.p), "at": now, "date": r.date,
                 "rank": int(r.day_rank), "seq": seq0 + i, "reasons": json.dumps(reasons(df.loc[i]))}
                for i, r in enumerate(df.itertuples())]
        c.execute(text(
            "INSERT INTO predictions (prediction_id, encounter_id, run_id, probability, predicted_class, risk_tier, "
            "status, scored_at, discharge_date, day_rank, seq, simulated_contact, reasons) "
            "VALUES (:pid, :pid, :run, :prob, :cls, :tier, 'scored', :at, :date, :rank, :seq, 0, :reasons)"), rows)

        new_sim = max(run["sim_today"], LAST_DAY.isoformat())
        c.execute(text("UPDATE analysis_runs SET sim_today = :d WHERE run_id = :r"), {"d": new_sim, "r": run["run_id"]})

        tiers = pd.Series([r["tier"] for r in rows]).value_counts().to_dict()
        audit.record(audit.PREDICTION_RUN, actor=None, target_type="prediction", target_id="bulk",
                     detail={"action": "demo_timeline_extension", "source": "held-out encounters (split='unused')",
                             "inserted": len(rows), "dates": [days[0], days[-1]], "tiers": tiers,
                             "sim_today": [run["sim_today"], new_sim]}, conn=c)

    print(f"Inserted {len(rows)} predictions dated {days[0]} .. {days[-1]} ({tiers}); "
          f"sim_today {run['sim_today']} -> {new_sim}")


if __name__ == "__main__":
    main()
