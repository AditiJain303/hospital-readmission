# Vita-Care Bridge: frontend

Plain HTML, CSS and JavaScript (ES modules). No build step. Libraries load from CDNs with pinned versions (see `index.html`).

## Run it

From the project root:

```
npx serve frontend
```

Or, with Python: `cd frontend` then `python -m http.server 5173`, and open http://127.0.0.1:5173.
VS Code Live Server also works (open `frontend/index.html`).

It must be served over http. Opening `index.html` straight from disk won't work, because ES modules and the mock JSON files need a server.

## Mock data vs the live API

All data goes through `js/api.js`. In `js/config.js`:

```js
export const USE_MOCKS = true;                 // false = call the live API
export const API_BASE = "http://127.0.0.1:8000";
```

Set `USE_MOCKS = false` to call the endpoints listed in the brief (`/api/worklist`, `/api/encounters/:id`, ...) at `API_BASE`.
In mock mode, creating follow-ups and logging outcomes updates an in-memory store, so the whole coordinator flow works without a backend. Reloading the page resets that store.

To see the error state, open the app with `?mockfail` in the URL (for example `http://127.0.0.1:5173/?mockfail#/coordinator/worklist`). The first request then fails with a 502.

## Where the mock numbers come from

`tools/build_mocks.py` builds every file in `mock/`. Run it from the project root:

```
python frontend/tools/build_mocks.py
```

It repeats the train/test split from `Random_forest.py` (StratifiedGroupKFold, 5 folds, seed 42). It then scores only the ~19,800 held-out test encounters with `random_forest_readmission.pkl`, through the same preprocessing as `mysql_connect/model_utils.py`.

- **Real:** risk scores, tiers, 30-day outcomes, subgroup metrics (including ROC-AUC), the Recall@K curve and feature importances.
- **Simulated:** discharge dates (encounters are split into days of 300, ending 27 Nov 2026) and all follow-up activity. The UI labels these as simulated.
- **"Why this patient":** rule-based. These are the patient's strongest recorded risk factors (prior stays, discharge destination, insulin changes and so on), not the model's internal weights.

Re-run the script after retraining the model.

## Structure

```
index.html            app shell, CDN scripts
css/                  tokens, base, layout, components, pages
js/main.js            entry: starts the hash router
js/router.js          #/<role>/<page>[/<id>]
js/api.js             live + mock implementations behind one interface, user-safe error messages
js/state.js           session, calendar (actual vs simulated dates), worklist capacity
js/charts.js          Chart.js defaults + off-screen chart images for PDFs
js/table.js           Tabulator defaults, keyboard-openable rows
js/components/        header, tabs, drawer, dialog, export menu, tier badge, stat strip, states
js/pages/             picker, coordinator/*, analyst/*
mock/                 generated JSON
tools/build_mocks.py  mock generator
```

## Routes

| Route | Page |
| --- | --- |
| `#/` | Role picker |
| `#/coordinator/worklist` | General worklist: every eligible discharge for a day (sign-in required) |
| `#/coordinator/register` | Add new patient (clinical roles) |
| `#/coordinator/followups` | My follow-ups: only yours; shows the Personnel ID sign-in form when signed out |
| `#/coordinator/patient/:id` | Patient panel as a full page (delete/restore actions per role) |
| `#/coordinator/admin-staff`, `admin-deleted`, `admin-audit` | Administrator: personnel & roles, deleted records, audit log |
| `#/analyst/overview`, `missed`, `subgroups`, `patterns` | Analyst workspace |
| `#/analyst/patient/:id` | Read-only patient panel |

Sign-in is embedded in the pages that need it (no separate login page). `js/components/signIn.js`
renders the form; signing in or out re-renders the current page. API errors are shown as plain
messages (`friendlyMessage` in `js/api.js`); the technical detail goes to the browser console.
