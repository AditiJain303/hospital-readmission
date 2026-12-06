"""Versioned, additive and reversible schema migrations (MySQL 8).

    python -m backend.migrate                 # backup, then apply pending migrations
    python -m backend.migrate --status        # show what is applied
    python -m backend.migrate --no-backup     # skip the automatic mysqldump (not recommended)
    python -m backend.migrate --downgrade 0003 --confirm-data-loss
                                              # undo one migration (see warnings below)

Upgrade rules: never DROP a table that holds clinical, account or audit data, never DELETE
existing clinical rows, never reset the database. A migration may remove a column only when
the same facts are stored elsewhere (normalisation), and it backs up first. Every step checks
the live schema first, so re-running is safe. Each migration is recorded in `schema_migrations`.

Downgrade removes the columns/tables a migration added. That DOES lose the data held
in them (phone numbers, soft-delete markers, staff accounts, audit history), so it
refuses to run without --confirm-data-loss, and it refuses to put NOT NULL back on
columns that now hold NULLs (that would need data to be invented).
"""
import argparse
import sys

from sqlalchemy import text

from .auth_db import auth_metadata
from .db import MEDICATION_DB_COLS, MEDICATION_STATUSES, engine
from .labels import ADM_TYPE, DEST, MED_LABEL, MEDICATION_COLUMNS, icd9_group, lab


# ----------------------------------------------------------------- helpers ---
def _q(conn, sql, **p):
    return conn.execute(text(sql), p)


def _schema(c):
    return _q(c, "SELECT DATABASE()").scalar()


def has_table(c, table):
    return bool(_q(c, "SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE() "
                      "AND TABLE_NAME = :t", t=table).scalar())


def has_column(c, table, column):
    return bool(_q(c, "SELECT COUNT(*) FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() "
                      "AND TABLE_NAME = :t AND COLUMN_NAME = :col", t=table, col=column).scalar())


def is_nullable(c, table, column):
    return _q(c, "SELECT IS_NULLABLE FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() "
                 "AND TABLE_NAME = :t AND COLUMN_NAME = :col", t=table, col=column).scalar() == "YES"


def has_constraint(c, table, name):
    return bool(_q(c, "SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS WHERE "
                      "CONSTRAINT_SCHEMA = DATABASE() AND TABLE_NAME = :t AND CONSTRAINT_NAME = :n",
                   t=table, n=name).scalar())


def has_index(c, table, name):
    return bool(_q(c, "SELECT COUNT(*) FROM information_schema.STATISTICS WHERE TABLE_SCHEMA = DATABASE() "
                      "AND TABLE_NAME = :t AND INDEX_NAME = :n", t=table, n=name).scalar())


def alter(c, table, clauses, log):
    if clauses:
        _q(c, f"ALTER TABLE `{table}` " + ", ".join(clauses))
        for cl in clauses:
            log.append(f"{table}: {cl.split(' CHECK ')[0][:110]}")


def add_columns(c, table, cols, log):
    alter(c, table, [f"ADD COLUMN `{n}` {ddl}" for n, ddl in cols if not has_column(c, table, n)], log)


def add_fk(c, table, name, cols, ref, ref_cols, on_delete, log):
    if not has_constraint(c, table, name):
        alter(c, table, [f"ADD CONSTRAINT `{name}` FOREIGN KEY ({cols}) REFERENCES `{ref}` ({ref_cols}) "
                         f"ON DELETE {on_delete}"], log)


def add_check(c, table, name, expr, log):
    if not has_constraint(c, table, name):
        alter(c, table, [f"ADD CONSTRAINT `{name}` CHECK ({expr})"], log)


def make_nullable(c, table, column, ddl, log):
    # A column a later migration removed (fresh databases are built without it) is skipped.
    if has_column(c, table, column) and not is_nullable(c, table, column):
        alter(c, table, [f"MODIFY COLUMN `{column}` {ddl} NULL"], log)


def drop_if(c, table, kind, name, log):
    exists = has_constraint(c, table, name) if kind in ("FOREIGN KEY", "CHECK") else \
        has_index(c, table, name) if kind == "INDEX" else has_column(c, table, name)
    if exists:
        stmt = {"FOREIGN KEY": f"DROP FOREIGN KEY `{name}`", "CHECK": f"DROP CHECK `{name}`",
                "INDEX": f"DROP INDEX `{name}`", "COLUMN": f"DROP COLUMN `{name}`"}[kind]
        alter(c, table, [stmt], log)


# ------------------------------------------------------- migration 0002 ------
ACCT_FK = "REFERENCES staff_accounts (account_id) ON DELETE SET NULL"
MED_STATUS_SQL = ", ".join(f"'{s}'" for s in MEDICATION_STATUSES)


def _preflight_0002(c):
    """Checks that the data already satisfies the new constraints. Nothing is changed."""
    problems = []
    for m in MEDICATION_DB_COLS:
        n = _q(c, f"SELECT COUNT(*) FROM encounters WHERE `{m}` NOT IN ({MED_STATUS_SQL})").scalar()
        if n:
            problems.append(f"encounters.{m}: {n} rows outside {MEDICATION_STATUSES}")
    n = _q(c, "SELECT COUNT(*) FROM followups f JOIN predictions p ON p.prediction_id = f.prediction_id "
              "WHERE p.encounter_id <> f.encounter_id").scalar()
    if n:
        problems.append(f"followups: {n} rows whose encounter_id disagrees with their prediction")
    n = _q(c, "SELECT COUNT(*) FROM followups WHERE status NOT IN ('assigned','in_progress','done')").scalar()
    if n:
        problems.append(f"followups: {n} rows with an unknown status")
    n = _q(c, "SELECT COUNT(*) FROM predictions WHERE risk_tier NOT IN ('High','Medium','Low')").scalar()
    if n:
        problems.append(f"predictions: {n} rows with an unknown risk tier")
    return problems


def up_0002(c, log):
    problems = _preflight_0002(c)
    if problems:
        raise SystemExit("Migration stopped before changing anything; existing data would violate "
                         "the new constraints:\n  " + "\n  ".join(problems))

    # 1. Auth tables (create_all skips tables that already exist).
    auth_metadata.create_all(c)
    for t in auth_metadata.tables:
        log.append(f"{t}: present")
    add_columns(c, "staff_accounts", [("password_changed_at", "DATETIME NULL")], log)
    add_fk(c, "staff_accounts", "fk_staff_accounts_staff", "staff_id", "staff", "staff_id", "SET NULL", log)

    # 2. patients: registry + soft delete (additive, nullable: historical rows untouched)
    add_columns(c, "patients", [
        ("full_name", "VARCHAR(128) NULL"), ("phone_number", "VARCHAR(32) NULL"),
        ("alternate_phone_number", "VARCHAR(32) NULL"),
        ("created_at", "DATETIME NULL"), ("created_by", "INT NULL"),
        ("updated_at", "DATETIME NULL"), ("updated_by", "INT NULL"),
        ("deleted_at", "DATETIME NULL"), ("deleted_by", "INT NULL"), ("delete_reason", "VARCHAR(500) NULL"),
    ], log)
    if not has_index(c, "patients", "ix_patients_deleted"):
        alter(c, "patients", ["ADD INDEX `ix_patients_deleted` (`deleted_at`)"], log)
    for col in ("created_by", "updated_by", "deleted_by"):
        add_fk(c, "patients", f"fk_patients_{col}", col, "staff_accounts", "account_id", "SET NULL", log)

    # 3. encounters: unknown outcome allowed, audit + soft delete columns, medication value checks
    make_nullable(c, "encounters", "readmit_30", "INT", log)
    add_columns(c, "encounters", [
        ("created_at", "DATETIME NULL"), ("created_by", "INT NULL"),
        ("deleted_at", "DATETIME NULL"), ("deleted_by", "INT NULL"),
        ("delete_reason", "VARCHAR(500) NULL"), ("deleted_via", "VARCHAR(16) NULL"),
    ], log)
    if not has_index(c, "encounters", "ix_enc_deleted"):
        alter(c, "encounters", ["ADD INDEX `ix_enc_deleted` (`deleted_at`)"], log)
    for col in ("created_by", "deleted_by"):
        add_fk(c, "encounters", f"fk_encounters_{col}", col, "staff_accounts", "account_id", "SET NULL", log)
    checks = [f"ADD CONSTRAINT `chk_enc_{m}` CHECK (`{m}` IN ({MED_STATUS_SQL}))"
              for m in MEDICATION_DB_COLS if not has_constraint(c, "encounters", f"chk_enc_{m}")]
    if not has_constraint(c, "encounters", "chk_enc_deleted_via"):
        checks.append("ADD CONSTRAINT `chk_enc_deleted_via` CHECK (`deleted_via` IN ('encounter','patient'))")
    alter(c, "encounters", checks, log)   # one table rebuild for all checks

    # 4. predictions: incomplete-data rows, unknown outcomes, live-score timestamp, integrity
    add_columns(c, "predictions", [("status", "VARCHAR(16) NOT NULL DEFAULT 'scored'"),
                                   ("scored_at", "DATETIME NULL")], log)
    make_nullable(c, "predictions", "probability", "DOUBLE", log)
    make_nullable(c, "predictions", "predicted_class", "INT", log)
    make_nullable(c, "predictions", "risk_tier", "VARCHAR(8)", log)
    make_nullable(c, "predictions", "readmitted_30d", "INT", log)
    if not has_index(c, "predictions", "uq_pred_pred_enc"):
        alter(c, "predictions", ["ADD UNIQUE KEY `uq_pred_pred_enc` (`prediction_id`, `encounter_id`)"], log)
    add_check(c, "predictions", "chk_pred_status", "`status` IN ('scored','incomplete-data')", log)
    add_check(c, "predictions", "chk_pred_tier", "`risk_tier` IN ('High','Medium','Low')", log)
    add_check(c, "predictions", "chk_pred_scored_has_score",
              "`status` <> 'scored' OR (`probability` IS NOT NULL AND `risk_tier` IS NOT NULL)", log)

    # 5. followups: who created it, last change, status vocabulary, encounter consistent with prediction
    add_columns(c, "followups", [("created_by", "INT NULL"), ("updated_at", "VARCHAR(19) NULL")], log)
    add_fk(c, "followups", "fk_followups_created_by", "created_by", "staff_accounts", "account_id", "SET NULL", log)
    add_fk(c, "followups", "fk_followups_pred_enc", "prediction_id, encounter_id",
           "predictions", "prediction_id, encounter_id", "RESTRICT", log)
    add_check(c, "followups", "chk_fu_status", "`status` IN ('assigned','in_progress','done')", log)

    # 6. medications reference table + normalised read view over the flat columns
    if not has_table(c, "medications"):
        _q(c, "CREATE TABLE medications (medication_id INT NOT NULL PRIMARY KEY, "
              "column_name VARCHAR(32) NOT NULL UNIQUE, display_name VARCHAR(64) NOT NULL, "
              "is_combination INT NOT NULL DEFAULT 0)")
        log.append("medications: created")
    for i, (csv_name, col) in enumerate(zip(MEDICATION_COLUMNS, MEDICATION_DB_COLS), start=1):
        _q(c, "INSERT IGNORE INTO medications (medication_id, column_name, display_name, is_combination) "
              "VALUES (:i, :cn, :d, :k)", i=i, cn=col, d=MED_LABEL[csv_name], k=int("-" in csv_name))
    union = "\nUNION ALL ".join(
        f"SELECT encounter_id, {i} AS medication_id, `{m}` AS status FROM encounters WHERE `{m}` <> 'No'"
        for i, m in enumerate(MEDICATION_DB_COLS, start=1))
    _q(c, f"CREATE OR REPLACE VIEW encounter_medications AS {union}")
    log.append("encounter_medications: view (re)created")


def down_0002(c, log):
    for t, col in (("encounters", "readmit_30"), ("predictions", "probability"),
                   ("predictions", "predicted_class"), ("predictions", "risk_tier"),
                   ("predictions", "readmitted_30d")):
        n = _q(c, f"SELECT COUNT(*) FROM `{t}` WHERE `{col}` IS NULL").scalar()
        if n:
            raise SystemExit(f"Cannot downgrade: {t}.{col} has {n} NULL values (registered patients with "
                             "unknown outcomes or incomplete data). Restoring NOT NULL would require "
                             "inventing values, so nothing was changed.")
    _q(c, "DROP VIEW IF EXISTS encounter_medications")
    _q(c, "DROP TABLE IF EXISTS medications")
    for name in ("chk_fu_status",):
        drop_if(c, "followups", "CHECK", name, log)
    for name in ("fk_followups_pred_enc", "fk_followups_created_by"):
        drop_if(c, "followups", "FOREIGN KEY", name, log)
    for col in ("created_by", "updated_at"):
        drop_if(c, "followups", "COLUMN", col, log)
    for name in ("chk_pred_scored_has_score", "chk_pred_tier", "chk_pred_status"):
        drop_if(c, "predictions", "CHECK", name, log)
    drop_if(c, "followups", "INDEX", "fk_followups_pred_enc", log)
    drop_if(c, "predictions", "INDEX", "uq_pred_pred_enc", log)
    for col in ("status", "scored_at"):
        drop_if(c, "predictions", "COLUMN", col, log)
    alter(c, "predictions", ["MODIFY COLUMN probability DOUBLE NOT NULL",
                             "MODIFY COLUMN predicted_class INT NOT NULL",
                             "MODIFY COLUMN risk_tier VARCHAR(8) NOT NULL",
                             "MODIFY COLUMN readmitted_30d INT NOT NULL"], log)
    for m in MEDICATION_DB_COLS + ["deleted_via"]:
        drop_if(c, "encounters", "CHECK", f"chk_enc_{m}", log)
    for col in ("created_by", "deleted_by"):
        drop_if(c, "encounters", "FOREIGN KEY", f"fk_encounters_{col}", log)
    drop_if(c, "encounters", "INDEX", "ix_enc_deleted", log)
    for col in ("created_at", "created_by", "deleted_at", "deleted_by", "delete_reason", "deleted_via"):
        drop_if(c, "encounters", "COLUMN", col, log)
    alter(c, "encounters", ["MODIFY COLUMN readmit_30 INT NOT NULL"], log)
    for col in ("created_by", "updated_by", "deleted_by"):
        drop_if(c, "patients", "FOREIGN KEY", f"fk_patients_{col}", log)
    drop_if(c, "patients", "INDEX", "ix_patients_deleted", log)
    for col in ("full_name", "phone_number", "alternate_phone_number", "created_at", "created_by",
                "updated_at", "updated_by", "deleted_at", "deleted_by", "delete_reason"):
        drop_if(c, "patients", "COLUMN", col, log)
    drop_if(c, "staff_accounts", "FOREIGN KEY", "fk_staff_accounts_staff", log)
    for t in ("audit_log", "sessions", "staff_accounts"):
        _q(c, f"DROP TABLE IF EXISTS `{t}`")
        log.append(f"{t}: dropped")


# ------------------------------------------------------- migration 0003 ------
# Normalisation (3NF / no duplicated facts):
#  * predictions held copies of patient and encounter attributes (age band, sex, race, admission
#    type, diagnosis group, discharge destination, prior stays, length of stay, medications, outcome).
#    They depend on the encounter / patient, not on the prediction, and had already drifted
#    (race/sex differing from the patient record). They are dropped; reads join encounters/patients.
#  * staff_accounts.full_name repeated staff.name for linked personnel (renaming an account left the
#    assignment list with the old name). The name now lives once: staff.name when linked.
#  * capacity_curve served only the removed Capacity planner; it held derived numbers only.
PRED_COPIES = [("age_band", "VARCHAR(16)"), ("sex", "VARCHAR(16)"), ("race", "VARCHAR(32)"),
               ("admission_type", "VARCHAR(48)"), ("diag_group", "VARCHAR(24)"),
               ("discharge_destination", "VARCHAR(48)"), ("prior_inpatient", "INT"),
               ("length_of_stay", "INT"), ("meds_active", "INT"), ("readmitted_30d", "INT")]
MEDS_ACTIVE = " + ".join(f"(e.`{m}` <> 'No')" for m in MEDICATION_DB_COLS)


def _preflight_0003(c):
    long_names = _q(c, "SELECT COUNT(*) FROM staff_accounts a JOIN staff s ON s.staff_id = a.staff_id "
                       "WHERE a.full_name IS NOT NULL AND CHAR_LENGTH(a.full_name) > 64").scalar()
    if long_names:
        raise SystemExit(f"Migration 0003 stopped before changing anything: {long_names} linked account "
                         "name(s) are longer than staff.name allows (64). Shorten them first.")


def up_0003(c, log):
    _preflight_0003(c)
    # 1. Personnel names: keep the account's (most recently edited) name on the staff record.
    n = _q(c, "UPDATE staff s JOIN staff_accounts a ON a.staff_id = s.staff_id SET s.name = a.full_name "
              "WHERE a.full_name IS NOT NULL AND a.full_name <> s.name").rowcount
    log.append(f"staff: {n} name(s) taken from the linked account")
    make_nullable(c, "staff_accounts", "full_name", "VARCHAR(128)", log)
    n = _q(c, "UPDATE staff_accounts SET full_name = NULL WHERE staff_id IS NOT NULL "
              "AND full_name IS NOT NULL").rowcount
    log.append(f"staff_accounts: {n} duplicated name(s) cleared (now read from staff.name)")

    # 2. predictions: drop the copied attributes (record how far they had drifted first).
    if has_column(c, "predictions", "race"):
        drift = _q(c, "SELECT SUM(NOT (p.race <=> COALESCE(pt.race, 'Not recorded'))), "
                      "SUM(NOT (p.sex <=> pt.gender)), SUM(NOT (p.age_band <=> e.age)) "
                      "FROM predictions p JOIN encounters e ON e.encounter_id = p.encounter_id "
                      "JOIN patients pt ON pt.patient_nbr = e.patient_nbr").one()
        log.append(f"predictions: copies disagreeing with source - race {int(drift[0] or 0)}, "
                   f"sex {int(drift[1] or 0)}, age band {int(drift[2] or 0)}")
    alter(c, "predictions", [f"DROP COLUMN `{col}`" for col, _ in PRED_COPIES
                             if has_column(c, "predictions", col)], log)

    # 3. Table used only by the removed Capacity planner (derived figures, rebuilt by load_db if needed).
    if has_table(c, "capacity_curve"):
        _q(c, "DROP TABLE capacity_curve")
        log.append("capacity_curve: dropped")


def down_0003(c, log):
    """Restores the old layout and refills the copies from encounters/patients."""
    add_columns(c, "predictions", PRED_COPIES, log)
    rows = _q(c, "SELECT p.prediction_id, e.age, pt.gender, COALESCE(pt.race, 'Not recorded') AS race, "
                 "e.admission_type_id, e.diag_1, e.discharge_disposition_id, e.number_inpatient, "
                 f"e.time_in_hospital, ({MEDS_ACTIVE}) AS meds, e.readmit_30 FROM predictions p "
                 "JOIN encounters e ON e.encounter_id = p.encounter_id "
                 "JOIN patients pt ON pt.patient_nbr = e.patient_nbr").mappings().all()
    upd = text("UPDATE predictions SET age_band = :a, sex = :s, race = :r, admission_type = :at, "
               "diag_group = :dg, discharge_destination = :d, prior_inpatient = :pi, length_of_stay = :l, "
               "meds_active = :m, readmitted_30d = :y WHERE prediction_id = :id")
    c.execute(upd, [{"id": r["prediction_id"], "a": r["age"], "s": r["gender"], "r": r["race"],
                     "at": lab(ADM_TYPE, r["admission_type_id"]), "dg": icd9_group(r["diag_1"]),
                     "d": lab(DEST, r["discharge_disposition_id"]), "pi": r["number_inpatient"],
                     "l": r["time_in_hospital"], "m": r["meds"], "y": r["readmit_30"]} for r in rows])
    log.append(f"predictions: {len(rows)} rows refilled")
    _q(c, "UPDATE staff_accounts a JOIN staff s ON s.staff_id = a.staff_id SET a.full_name = s.name "
          "WHERE a.full_name IS NULL")
    _q(c, "UPDATE staff_accounts SET full_name = username WHERE full_name IS NULL")
    alter(c, "staff_accounts", ["MODIFY COLUMN `full_name` VARCHAR(128) NOT NULL"], log)
    _q(c, "CREATE TABLE IF NOT EXISTS capacity_curve (pct INT NOT NULL PRIMARY KEY, recall DOUBLE NULL)")
    log.append("capacity_curve: recreated empty (rebuild with load_db on a fresh database)")


MIGRATIONS = [
    ("0002", "Auth tables, patient registry + soft delete, nullable outcomes, integrity constraints, "
             "medications reference + view", up_0002, down_0002),
    ("0003", "Normalisation: predictions read patient/encounter attributes from their source tables, "
             "personnel name stored once, capacity_curve removed", up_0003, down_0003),
]


# -------------------------------------------------------------------- runner --
def _ensure_ledger(c):
    _q(c, "CREATE TABLE IF NOT EXISTS schema_migrations (version VARCHAR(32) NOT NULL PRIMARY KEY, "
          "description VARCHAR(255) NOT NULL, applied_at DATETIME NOT NULL)")


def applied(c):
    _ensure_ledger(c)
    return {r[0] for r in _q(c, "SELECT version FROM schema_migrations")}


def upgrade(backup=True, verbose=True):
    if engine.dialect.name != "mysql":
        raise SystemExit("Migrations target MySQL 8.")
    with engine.begin() as c:
        pending = [m for m in MIGRATIONS if m[0] not in applied(c)]
    if not pending:
        if verbose:
            print("Database schema is up to date. Nothing to do.")
        return []
    if backup:
        from .backup_db import backup as do_backup
        path = do_backup("pre_migration")
        print(f"Backup written: {path}")
    done = []
    for version, desc, up, _ in pending:
        log = []
        # MySQL DDL auto-commits per statement, so each step is written to be
        # independently re-runnable; the ledger row is written only after all steps succeed.
        with engine.begin() as c:
            up(c, log)
            _q(c, "INSERT INTO schema_migrations (version, description, applied_at) VALUES (:v, :d, NOW())",
               v=version, d=desc[:255])
        if verbose:
            print(f"Applied {version}: {desc}")
            for line in log:
                print(f"   {line}")
        done.append(version)
    return done


def downgrade(version, confirm):
    if not confirm:
        raise SystemExit("Downgrade drops the columns and tables this migration added, including staff "
                         "accounts, audit history, patient phone numbers and soft-delete markers.\n"
                         "Take a backup first (python -m backend.backup_db), then re-run with "
                         "--confirm-data-loss if you really want this.")
    m = next((m for m in MIGRATIONS if m[0] == version), None)
    if not m:
        raise SystemExit(f"Unknown migration {version}.")
    from .backup_db import backup as do_backup
    print(f"Backup written: {do_backup('pre_downgrade')}")
    log = []
    with engine.begin() as c:
        if version not in applied(c):
            raise SystemExit(f"{version} is not applied.")
        m[3](c, log)
        _q(c, "DELETE FROM schema_migrations WHERE version = :v", v=version)
    print(f"Reverted {version}")
    for line in log:
        print(f"   {line}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--no-backup", action="store_true")
    ap.add_argument("--downgrade", metavar="VERSION")
    ap.add_argument("--confirm-data-loss", action="store_true")
    a = ap.parse_args()
    if a.status:
        with engine.begin() as c:
            done = applied(c)
        for v, d, *_ in MIGRATIONS:
            print(f"[{'x' if v in done else ' '}] {v}  {d}")
        return
    if a.downgrade:
        return downgrade(a.downgrade, a.confirm_data_loss)
    upgrade(backup=not a.no_backup)


if __name__ == "__main__":
    sys.exit(main())
