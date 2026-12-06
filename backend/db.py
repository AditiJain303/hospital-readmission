"""Database connection and table definitions (MySQL 8).

These definitions describe the live, normalised schema:

  patients (1) ──< encounters (N) ──1:1── predictions ──1:0..1── followups ──< followup_events
                     │  └─ FK admission_type / admission_source / discharge_disposition (lookups)
                     └─ 23 flat medication columns (kept flat for the ML feature pipeline;
                        `medications` + the `encounter_medications` view give the normalised view)

Operational columns added by backend/migrate.py (created_*, deleted_*, status, scored_at, ...)
are listed here too so a fresh database built by load_db.py matches a migrated one.
Foreign keys to staff_accounts (which lives in auth_db.auth_metadata) are added by
backend/migrate.py with raw SQL because they cross MetaData objects.
"""
from sqlalchemy import (BigInteger, Column, DateTime, ForeignKey, ForeignKeyConstraint, Index,
                        Integer, MetaData, String, Table, Text, UniqueConstraint, create_engine)

from sqlalchemy import Float as _Float

from .settings import DB_URL


Float = _Float(53)  # DOUBLE on MySQL (plain FLOAT there is single precision)

engine = create_engine(DB_URL, pool_pre_ping=True, pool_recycle=1800)
metadata = MetaData()

MEDICATION_DB_COLS = ["metformin", "repaglinide", "nateglinide", "chlorpropamide", "glimepiride",
                      "acetohexamide", "glipizide", "glyburide", "tolbutamide", "pioglitazone",
                      "rosiglitazone", "acarbose", "miglitol", "troglitazone", "tolazamide", "examide",
                      "citoglipton", "insulin", "glyburide_metformin", "glipizide_metformin",
                      "glimepiride_pioglitazone", "metformin_rosiglitazone", "metformin_pioglitazone"]
MEDICATION_STATUSES = ("No", "Steady", "Up", "Down")

# Raw encounter columns from diabetic_data.csv ('-' in names becomes '_').
# race and gender are patient attributes and live on `patients`.
INT_COLS = ["admission_type_id", "discharge_disposition_id", "admission_source_id",
            "time_in_hospital", "num_lab_procedures", "num_procedures", "num_medications",
            "number_outpatient", "number_emergency", "number_inpatient", "number_diagnoses"]
LOOKUP_INT_COLS = {"admission_type_id", "discharge_disposition_id", "admission_source_id"}
STR_COLS = ["age", "weight", "payer_code", "medical_specialty",
            "diag_1", "diag_2", "diag_3", "max_glu_serum", "A1Cresult",
            *MEDICATION_DB_COLS, "change", "diabetesMed", "readmitted"]
PATIENT_COLS = ["race", "gender"]

# ------------------------------------------------------------------ lookups --
admission_type = Table(
    "admission_type", metadata,
    Column("admission_type_id", Integer, primary_key=True, autoincrement=False),
    Column("description", String(128), nullable=False),
)
admission_source = Table(
    "admission_source", metadata,
    Column("admission_source_id", Integer, primary_key=True, autoincrement=False),
    Column("description", String(128), nullable=False),
)
discharge_disposition = Table(
    "discharge_disposition", metadata,
    Column("discharge_disposition_id", Integer, primary_key=True, autoincrement=False),
    Column("description", String(128), nullable=False),
)

# Reference list of the 23 diabetes medications (one row per flat encounter column).
medications = Table(
    "medications", metadata,
    Column("medication_id", Integer, primary_key=True, autoincrement=False),
    Column("column_name", String(32), nullable=False, unique=True),   # encounters.<column_name>
    Column("display_name", String(64), nullable=False),
    Column("is_combination", Integer, nullable=False, default=0),
)

# ------------------------------------------------------------------ patients --
patients = Table(
    "patients", metadata,
    Column("patient_nbr", BigInteger, primary_key=True, autoincrement=False),
    Column("race", String(64)),
    Column("gender", String(64)),
    # contact + registry (registered patients only; NULL for the historical dataset)
    Column("full_name", String(128)),
    Column("phone_number", String(32)),
    Column("alternate_phone_number", String(32)),
    Column("created_at", DateTime), Column("created_by", Integer),
    Column("updated_at", DateTime), Column("updated_by", Integer),
    # soft delete
    Column("deleted_at", DateTime), Column("deleted_by", Integer), Column("delete_reason", String(500)),
    Index("ix_patients_deleted", "deleted_at"),
)

encounters = Table(
    "encounters", metadata,
    Column("encounter_id", BigInteger, primary_key=True, autoincrement=False),
    Column("patient_nbr", BigInteger, ForeignKey("patients.patient_nbr"), nullable=False, index=True),
    *[Column(c, Integer, ForeignKey(f"{c[:-3]}.{c}"), nullable=False) if c in LOOKUP_INT_COLS
      else Column(c, Integer) for c in INT_COLS],
    *[Column(c, String(64)) for c in STR_COLS],
    Column("readmit_30", Integer),                        # NULL = outcome not known yet (new registrations)
    Column("split", String(8), nullable=False),          # 'train' | 'test' | 'unused' | 'new'
    Column("created_at", DateTime), Column("created_by", Integer),   # set for app registrations
    Column("deleted_at", DateTime), Column("deleted_by", Integer),
    Column("delete_reason", String(500)), Column("deleted_via", String(16)),   # 'encounter' | 'patient'
    Index("ix_enc_deleted", "deleted_at"),
)

analysis_runs = Table(
    "analysis_runs", metadata,
    Column("run_id", Integer, primary_key=True, autoincrement=False),
    Column("model_version", String(32), nullable=False),
    Column("roc_auc", Float), Column("threshold", Float),
    Column("tier_medium", Float), Column("tier_high", Float),
    Column("overall_recall", Float), Column("n_test", Integer),
    Column("sim_today", String(10)), Column("first_date", String(10)),
    Column("daily_discharges", Integer), Column("readmission_rate", Float),
    Column("created_at", String(19)),
)

# One row per scored encounter. prediction_id == encounter_id (one model run).
predictions = Table(
    "predictions", metadata,
    Column("prediction_id", BigInteger, primary_key=True, autoincrement=False),
    Column("encounter_id", BigInteger, ForeignKey("encounters.encounter_id"), nullable=False, unique=True),
    Column("run_id", Integer, ForeignKey("analysis_runs.run_id"), nullable=False),
    # nullable so an 'incomplete-data' encounter can be stored without a fabricated score
    Column("probability", Float),
    Column("predicted_class", Integer),
    Column("risk_tier", String(8)),
    Column("status", String(16), nullable=False, server_default="scored"),  # scored | incomplete-data
    Column("scored_at", DateTime),                          # real timestamp for live scores
    Column("discharge_date", String(10), nullable=False),   # SIMULATED for the dataset, actual for 'new'
    Column("day_rank", Integer, nullable=False),             # rank by risk within the day (dataset)
    Column("seq", Integer, nullable=False),                  # stable row order for analytics
    Column("simulated_contact", Integer, nullable=False),   # SIMULATED follow-up flag
    Column("reasons", Text, nullable=False),                # JSON list (rule-based)
    # Age band, sex, race, diagnosis group, discharge destination, prior stays, length of stay,
    # medications and the 30-day outcome are NOT stored here: they belong to `encounters` / `patients`
    # and are joined in when read (migration 0003 removed the old copies).
    UniqueConstraint("prediction_id", "encounter_id", name="uq_pred_pred_enc"),
    Index("ix_pred_date_prob", "discharge_date", "probability"),
)

staff = Table(
    "staff", metadata,
    Column("staff_id", String(8), primary_key=True),
    Column("name", String(64), nullable=False),
    Column("role", String(64), nullable=False, default=""),
)

followups = Table(
    "followups", metadata,
    Column("followup_id", String(16), primary_key=True),
    Column("prediction_id", BigInteger, ForeignKey("predictions.prediction_id"), nullable=False, unique=True),
    Column("encounter_id", BigInteger, ForeignKey("encounters.encounter_id"), nullable=False),
    Column("action_type", String(128), nullable=False),
    Column("assigned_to", String(8), ForeignKey("staff.staff_id")),
    Column("override_reason", String(500)),
    Column("status", String(16), nullable=False),     # assigned | in_progress | done
    Column("created_at", String(19), nullable=False),
    Column("due_at", String(19), nullable=False),
    Column("created_by", Integer),                    # staff_accounts.account_id
    Column("updated_at", String(19)),
    ForeignKeyConstraint(["prediction_id", "encounter_id"],
                         ["predictions.prediction_id", "predictions.encounter_id"],
                         name="fk_followups_pred_enc"),
    Index("ix_fu_status_staff", "status", "assigned_to"),
)

followup_events = Table(
    "followup_events", metadata,
    Column("event_id", Integer, primary_key=True, autoincrement=True),
    Column("followup_id", String(16), ForeignKey("followups.followup_id"), nullable=False, index=True),
    Column("event_type", String(32), nullable=False),
    Column("note", String(1000), nullable=False, default=""),
    Column("staff_id", String(8), ForeignKey("staff.staff_id")),
    Column("at", String(19), nullable=False),
)

subgroup_metrics = Table(
    "subgroup_metrics", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("group_type", String(24), nullable=False),   # 'overall' | age | sex | race | admission_type | diagnosis
    Column("group_value", String(48), nullable=False),
    Column("n", Integer), Column("readmission_rate", Float), Column("recall", Float),
    Column("precision", Float), Column("fnr", Float), Column("roc_auc", Float),
)

diagnosis_combos = Table(
    "diagnosis_combos", metadata,
    Column("combination", String(160), primary_key=True),
    Column("n", Integer), Column("readmission_rate", Float), Column("lift", Float), Column("avg_risk", Float),
)

high_risk_profiles = Table(
    "high_risk_profiles", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("age_band", String(16)), Column("diag_group", String(24)), Column("prior_inpatient", String(24)),
    Column("n", Integer), Column("share_of_high", Float), Column("readmission_rate", Float),
)

feature_importance = Table(
    "feature_importance", metadata,
    Column("rank", Integer, primary_key=True, autoincrement=False),
    Column("feature", String(64)), Column("importance", Float),
)

