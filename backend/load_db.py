"""Fill an EMPTY database from diabetic_data.csv and the saved model.

Run from the project folder (the one containing backend/ and frontend/):
    python -m backend.load_db                       # fresh database only
    python -m backend.load_db --csv path/to/diabetic_data.csv

This builds the analytics tables from scratch, so it refuses to run on a database
that already holds patients, registrations or follow-ups. Use backend.migrate to
upgrade an existing database instead. --reset-everything exists for throwaway
development databases only: it takes a backup first, then DROPS all app tables
(including registered patients, follow-ups, staff accounts and audit history).
"""
import argparse

from sqlalchemy import inspect, text

from .auth_db import auth_metadata
from .db import engine, metadata
from .pipeline import ROOT, build

ORDER = ["admission_type", "admission_source", "discharge_disposition", "patients", "encounters",
         "analysis_runs", "predictions", "staff", "followups", "followup_events",
         "subgroup_metrics", "diagnosis_combos", "high_risk_profiles", "feature_importance"]


def _has_data():
    existing = set(inspect(engine).get_table_names())
    with engine.connect() as c:
        return {t: c.execute(text(f"SELECT COUNT(*) FROM `{t}`")).scalar()
                for t in ("patients", "encounters", "followups", "staff_accounts") if t in existing}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", default=str(ROOT / "diabetic_data.csv"))
    ap.add_argument("--reset-everything", action="store_true",
                    help="DEV ONLY: back up, then drop and rebuild every table")
    args = ap.parse_args()

    populated = {t: n for t, n in _has_data().items() if n}
    if populated and not args.reset_everything:
        raise SystemExit("This database already has data (" + ", ".join(f"{t}: {n:,}" for t, n in populated.items())
                         + ").\nNothing was changed. To upgrade an existing database run:  python -m backend.migrate")

    frames = build(args.csv)

    if populated:
        from .backup_db import backup
        print(f"Backup written: {backup('pre_reset')}")
        auth_metadata.drop_all(engine)
        with engine.begin() as c:
            c.execute(text("DROP VIEW IF EXISTS encounter_medications"))
            c.execute(text("DROP TABLE IF EXISTS schema_migrations"))
    print("Creating tables...")
    metadata.drop_all(engine)
    metadata.create_all(engine)
    auth_metadata.create_all(engine)

    for name in ORDER:
        df = frames[name]
        cols = [c.name for c in metadata.tables[name].columns]
        df = df[[c for c in cols if c in df.columns]]
        df = df.astype(object).where(df.notna(), None)
        print(f"  {name:22s} {len(df):>7,} rows")
        df.to_sql(name, engine, if_exists="append", index=False, chunksize=2000,
                  method="multi" if engine.dialect.name == "mysql" else None)

    # constraints, medications reference table and view (idempotent)
    from .migrate import upgrade
    upgrade(backup=False, verbose=False)

    with engine.connect() as c:
        run = c.execute(text("SELECT roc_auc, overall_recall, n_test FROM analysis_runs")).one()
        hi = c.execute(text("SELECT COUNT(*), AVG(e.readmit_30) FROM predictions p JOIN encounters e "
                            "ON e.encounter_id = p.encounter_id WHERE p.risk_tier='High'")).one()
        missed = c.execute(text("SELECT COUNT(*) FROM predictions p JOIN encounters e ON e.encounter_id = "
                                "p.encounter_id WHERE p.risk_tier='Low' AND e.readmit_30=1")).scalar()
    print("\nCheck these against the app:")
    print(f"  ROC-AUC {run.roc_auc:.3f} | recall at threshold {run.overall_recall:.1%} | test encounters {run.n_test:,}")
    print(f"  High tier {hi[0] / run.n_test:.1%} of patients, {float(hi[1]):.1%} readmitted")
    print(f"  Readmitted but scored Low: {missed}")
    print("Next: create sign-in accounts with  python -m backend.personnel bootstrap")


if __name__ == "__main__":
    main()
