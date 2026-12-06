# Backend: MySQL + model + API

One FastAPI app. It reads and writes the MySQL `readmission` database and serves every
`/api/...` endpoint the frontend calls. Risk scores come from the saved Random Forest
(`random_forest_readmission.pkl`, loaded through `model_utils.py`).

```
diabetic_data.csv + random_forest_readmission.pkl
        │  python -m backend.load_db        (EMPTY database only)
        │  python -m backend.migrate        (existing database: safe, additive upgrades)
        ▼
MySQL "readmission" (patients, encounters, predictions, follow-ups, staff, accounts, audit, ...)
        │  uvicorn backend.main:app
        ▼
FastAPI on http://127.0.0.1:8000  ◄── frontend (frontend/js/config.js: USE_MOCKS = false)
```

## Run it (Windows PowerShell, from the project folder that contains `backend\` and `frontend\`)

```powershell
.\.venv\Scripts\Activate.ps1                      # if you use the project's virtual environment
pip install -r backend\requirements.txt           # once
python -m backend.migrate                         # backs up, then applies pending schema upgrades (safe to re-run)
python -m backend.personnel bootstrap --out "$env:USERPROFILE\Desktop\initial_credentials.txt"   # once: sign-in accounts
uvicorn backend.main:app --reload                 # API -> http://127.0.0.1:8000/health
```

In a second terminal: `python -m http.server 5173 --bind 127.0.0.1 --directory frontend`
(or `npx serve frontend -l 5173`), then open http://127.0.0.1:5173.

Tests (they use the real database and remove everything they create):
`python -m pytest backend\tests -q`

## Personnel accounts and sign-in

* People sign in with their **Personnel ID** (the staff id, e.g. `s01`; for accounts without
  one, the username, e.g. `admin`) and password. The form is embedded in **My follow-ups**
  (and in any other page that needs a session). There is no separate login page.
* Passwords are stored only as Argon2id hashes. Nobody, including administrators, can read
  a password or hash through the app or API. Sessions are random tokens stored as SHA-256 hashes,
  expire after 12 h, and are revoked on sign-out, password change/reset or suspension.
* Five failed attempts lock an account for 15 minutes. Login attempts are rate-limited.

| Task | How |
| --- | --- |
| First setup | `python -m backend.personnel bootstrap --out <file>`: one account per staff member (Personnel ID = staff id) plus `admin` and `analyst`, each with a random temporary password written once to `<file>` |
| List personnel | `python -m backend.personnel list` (roles, status, follow-up counts; no secrets) |
| New account | Admin → **Personnel** page, or `python -m backend.personnel create --username ... --full-name ... --role ...` |
| Forgotten password | Admin → Personnel → **Set password**, or `python -m backend.personnel reset-password s01` |
| Change own password | Header menu → **Change password** |

## Roles (enforced by the API, not just hidden in the UI)

| Role | Can do |
| --- | --- |
| Care Coordinator | General worklist, register patients, create follow-ups and assign them to an active, verified Nurse account (or themselves), reassign open follow-ups they created, monitor the follow-ups they delegated (status, notes, history), own follow-ups, delete records they registered |
| Nurse | General worklist, register patients, take follow-ups for themselves, work the follow-ups assigned to them (log contact attempts/outcomes, notes, status, close), delete records they registered |
| Quality Improvement Analyst | Analytics, read-only patient panels |
| Administrator (extra role, never a required step) | Everything above, plus: personnel/roles/assignments (no credentials), set passwords, see anyone's follow-ups, delete any record, review and restore deleted records, audit log |

"Certified" = an administrator has verified the account (`is_verified`) and it is `active`.
Unverified, suspended or inactive accounts cannot sign in.

**General worklist vs My follow-ups.** The worklist (`GET /api/worklist`) shows every eligible
(scored, not deleted) discharge for a day to any signed-in clinical user, whoever it is assigned
to. My follow-ups (`GET /api/followups`) is limited in the SQL query: a Nurse gets only the
follow-ups assigned to their Personnel ID (asking for someone else's gets 403); a Care Coordinator
gets the ones assigned to them plus the ones they created (`?scope=mine|delegated`, `?assigned_to=`
narrow that); an administrator gets everyone's. Another person's follow-up appears in patient
panels only as "assigned to X" with no notes or history.

**Delegation (Care Coordinator → Nurse).** `GET /api/followups/assignees` lists who the caller may
assign to (name, job title, access role only). A Care Coordinator may assign to themselves or to a
person whose *account* role (`staff_accounts.role`, not the `staff.role` job title) is Nurse with an
active, verified account; an administrator to anyone on the staff list; a nurse only to themselves.
`PATCH /api/followups/{id}` is field-level: the assignee changes status/outcome fields; the
coordinator who created an open follow-up changes `assigned_to`/`due_at` only; administrators
change anything. Only the assignee (or an admin) logs outcomes (`POST .../events`), so a
coordinator never records contact on a nurse's behalf. Closed follow-ups accept no more outcomes
and only an administrator can reopen them (409 otherwise). Refused assignments get 403 and an
`access.denied` audit entry; reassignments are audited with from/to.

## Registration and scoring

`POST /api/patients/register` validates every field (lookup codes exist, ICD-9 format, ranges,
no future discharge date, no "expired" discharge), then in one transaction writes
`patients` → `encounters` → `predictions`.

* **Diabetes medications:** all 23 drug statuses (No/Steady/Up/Down) are collected and stored in
  the flat encounter columns. The model uses them through the two features it was trained on,
  `n_meds_active` (drugs not "No") and `n_meds_changed` (drugs "Up"/"Down"), computed by
  `model_utils.preprocess`, the same feature engineering as `Random_forest.py`. No hand-made weights.
  If medications aren't sent at all, the encounter is saved as `incomplete-data` with no score.
* Missing optional inputs (specialty, secondary diagnoses) go to the model as missing values,
  so the pipeline's own imputers treat them exactly as in training.
* The new encounter's 30-day outcome is unknown, so `readmit_30` / `readmitted_30d` are NULL.
  It is never counted as "not readmitted".
* Duplicates are refused: same name + phone for a new patient; same admission on the same
  discharge date for an existing patient.

## Deleting records (soft delete)

* `DELETE /api/encounters/{id}` hides one hospital stay. The patient and their other encounters stay.
* `DELETE /api/patients/{id}` hides the profile and its active encounters (`deleted_via='patient'`).
* Nothing is erased: predictions, follow-ups, events and audit rows remain, and foreign keys
  (`ON DELETE RESTRICT`) block hard deletes. Deleted rows drop out of worklists, follow-up
  lists and live analytics. Admins restore them from **Deleted records**.

## Dates

* **Actual dates** (server clock): registrations, their discharge dates, follow-up times, "today".
* **Simulated dates**: the historical dataset has no dates, so its held-out encounters sit on
  simulated discharge days ending on `analysis_runs.sim_today` (27 Nov 2026). The UI labels them.
* `GET /api/calendar` returns both. The worklist opens on the latest day that has discharges.
* Outcomes of registered patients are not shown before the 30-day window has closed.

## Analytics

Operational analytics (Overview, Missed, Cohorts) are computed from the live tables on every
request (cached only until a registration, deletion or restore changes the data) and exclude
deleted records. Overview has a **Live operations** strip read straight from `followups`.
Readmission rates use only encounters with a known outcome. Model-evaluation results
(subgroups, diagnosis combinations, profiles, feature importance) are the
held-out test-set metrics written by `load_db` and are deliberately static.

## Errors

Every failure returns `{"detail": "<plain message>"}`. Unexpected errors are logged on the server
with a stack trace and a reference code, and the user sees "Something went wrong… (Reference abc123)".
The frontend (`frontend/js/api.js`) never displays text that looks technical.

## Database changes (migration 0002)

`python -m backend.migrate` takes a mysqldump backup into `backups\` first, then (only where
missing): creates `staff_accounts`, `sessions`, `audit_log`, `medications`, `schema_migrations`
and the `encounter_medications` view; adds registry + soft-delete columns to `patients`, audit +
soft-delete columns to `encounters`, `status`/`scored_at` to `predictions`, `created_by`/
`updated_at` to `followups`; makes outcome/score columns nullable; adds CHECK constraints
(medication values, tiers, statuses, "scored ⇒ has a score") and foreign keys (accounts ↔ staff,
followups (prediction, encounter) → predictions). It never drops tables or changes existing rows.
`--status` shows what's applied. `--downgrade 0002 --confirm-data-loss` reverses it (this drops the
added columns, including phone numbers and accounts, so it backs up first and refuses if it would
have to invent data). `python -m backend.backup_db` makes a backup on demand.

`python -m backend.load_db` is for an **empty** database only and refuses to touch one with data.

## Files

| File | What it does |
| --- | --- |
| `settings.py` / `clock.py` | Settings from `backend/.env`; actual vs simulated dates |
| `db.py` / `auth_db.py` | Table definitions (clinical/analytics; accounts/sessions/audit) |
| `migrate.py` / `backup_db.py` | Versioned additive migrations; mysqldump backups |
| `schema_mysql.sql` | The live schema as SQL (reference) |
| `main.py` | Worklist, encounters, follow-ups, analytics endpoints |
| `routes_auth.py` / `accounts.py` / `security.py` / `deps.py` | Sign-in, sessions, roles, admin personnel |
| `routes_patients.py` / `registration.py` / `records.py` | Registration + scoring, contact details, soft delete/restore |
| `personnel.py` / `create_admin.py` | Command-line account management |
| `errors.py` / `audit.py` | User-safe error responses; append-only audit log |
| `model_utils.py` / `pipeline.py` / `labels.py` / `load_db.py` | Model preprocessing + scoring; initial build from the CSV |
| `tests/` | API, RBAC, registration, deletion, analytics and mock-vs-live contract tests |

**scikit-learn must be 1.7.2.** The model was saved with it; other versions may fail to load it.
