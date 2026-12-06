// One module for all data access. USE_MOCKS (config.js) switches between
// the JSON files in /mock (plus an in-memory store) and the live API.
// Milestone C: live API auto-injects state.token and handles 401 redirects.
import { API_BASE, USE_MOCKS, MOCK_BASE, MOCK_LATENCY_MS, SIM_TODAY, DUE_HOURS, OUTCOME_EVENTS } from "./config.js";

let _state = null;
function getState() {
  if (!_state) {
    // Lazy-import to avoid circular dependency (state imports this for logout)
    _state = import("./state.js").then(m => m.state);
  }
  return _state;
}

// Plain-language fallbacks. Raw server details never reach the screen; they go to the
// browser console (developer log) instead.
const STATUS_TEXT = {
  0: "Can't reach the risk service right now. Check your connection and try again.",
  400: "That request couldn't be completed. Please check the details and try again.",
  401: "Please sign in with your Personnel ID and password.",
  403: "You don't have permission to do this.",
  404: "That record could not be found. It may have been removed.",
  409: "This conflicts with information that is already saved.",
  413: "That is too much information to send at once.",
  422: "Some of the information entered isn't valid. Please check the form.",
  423: "This account is temporarily locked. Try again later.",
  429: "Too many attempts. Wait a minute and try again.",
  500: "Something went wrong on our side. Please try again in a moment.",
  501: "This isn't available in demo mode.",
  502: "The risk service is temporarily unavailable. Please try again shortly.",
  503: "The risk service is temporarily unavailable. Please try again shortly.",
  504: "The risk service took too long to respond. Please try again.",
};
// Anything that looks like code, file paths, SQL or stack traces is never shown to users.
const TECHNICAL = /traceback|exception|\bstack\b|\b\w+\.(py|js|mjs|sql|pkl|env)\b|sqlalchemy|pymysql|errno|select\s.+\sfrom|insert\s+into|python\s+-m|uvicorn|node_modules|\bundefined\b|\bnull\b|<\/?html|\{\s*"/i;
// Case-sensitive: NaN and error class names (KeyError, TypeError, IntegrityError, ...)
const TECHNICAL_CS = /\bNaN\b|\b[A-Z][a-zA-Z]*(Error|Exception)\b/;

export function friendlyMessage(status, detail) {
  if (typeof detail === "string") {
    const d = detail.trim();
    if (d && d.length <= 300 && !TECHNICAL.test(d) && !TECHNICAL_CS.test(d)) return d;
  }
  return STATUS_TEXT[status] || (status >= 500 ? STATUS_TEXT[500] : STATUS_TEXT[400]);
}

export class ApiError extends Error {
  constructor(status, message, detail) {
    super(friendlyMessage(status, message));
    this.status = status;
    this.detail = detail ?? message;     // developer detail (console only)
  }
}

/* ---------------- Live API ---------------- */
function qs(params = {}) {
  const p = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => {
    if (v == null || v === "" || (Array.isArray(v) && !v.length)) return;
    p.set(k, Array.isArray(v) ? v.join(",") : v);
  });
  const s = p.toString();
  return s ? `?${s}` : "";
}
async function http(method, path, { query, body, token } = {}) {
  let res;
  const headers = {};
  if (body) headers["Content-Type"] = "application/json";
  // Auto-inject token from state if not explicitly passed (and not a login/public route)
  if (!token && !path.includes("/login")) {
    const st = await getState();
    if (st.token) token = st.token;
  }
  if (token) headers["Authorization"] = `Bearer ${token}`;
  try {
    res = await fetch(`${API_BASE}${path}${qs(query)}`, {
      method,
      headers,
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch (err) {
    console.error(`[api] ${method} ${path}: network error`, err);
    throw new ApiError(0, null, String(err));
  }
  let payload = null;
  if (res.status !== 204) {
    try { payload = await res.json(); } catch { payload = null; }
  }
  if (res.status === 401 && !path.includes("/auth/login")) {
    // Session expired, revoked or missing: forget it locally. Pages listening for the
    // "auth" event show the embedded sign-in form again (no separate login page).
    if (token) {
      const { clearAuth } = await import("./state.js");
      clearAuth();
    }
  }
  if (!res.ok) {
    const detail = payload && typeof payload.detail === "string" ? payload.detail : null;
    console.error(`[api] ${method} ${path} -> ${res.status}`, payload ?? "(no JSON body)");
    throw new ApiError(res.status, detail, payload);
  }
  if (res.status !== 204 && payload === null) {
    console.error(`[api] ${method} ${path}: response was not JSON`);
    throw new ApiError(502, null, "invalid JSON");
  }
  return payload;
}

const live = {
  // Auth (Milestone C)
  login: (body) => http("POST", "/api/auth/login", { body }),
  logout: () => http("POST", "/api/auth/logout"),
  me: () => http("GET", "/api/auth/me"),
  changePassword: (body) => http("POST", "/api/auth/password", { body }),
  calendar: () => http("GET", "/api/calendar"),
  reference: () => http("GET", "/api/reference"),
  followupStats: () => http("GET", "/api/followups/stats"),
  deleteEncounter: (id, reason) => http("DELETE", `/api/encounters/${id}`, { body: { reason: reason || null } }),
  deletePatient: (id, reason) => http("DELETE", `/api/patients/${id}`, { body: { reason: reason || null } }),
  restoreEncounter: (id) => http("POST", `/api/encounters/${id}/restore`),
  restorePatient: (id) => http("POST", `/api/patients/${id}/restore`),
  adminDeleted: () => http("GET", "/api/admin/deleted"),
  adminPersonnel: () => http("GET", "/api/admin/personnel"),
  adminResetPassword: (id, password) => http("POST", `/api/admin/accounts/${id}/password`, { body: { password } }),
  // Existing analytics/worklist (token auto-injected by http())
  worklist: (q) => http("GET", "/api/worklist", { query: q }),
  encounter: (id) => http("GET", `/api/encounters/${id}`),
  patient: (id) => http("GET", `/api/patients/${id}`),
  createFollowup: (body) => http("POST", "/api/followups", { body }),
  updateFollowup: (id, body) => http("PATCH", `/api/followups/${id}`, { body }),
  addEvent: (id, body) => http("POST", `/api/followups/${id}/events`, { body }),
  followups: (q) => http("GET", "/api/followups", { query: q }),
  // People the signed-in person may assign a follow-up to (decided by the API, per role).
  followupAssignees: () => http("GET", "/api/followups/assignees"),
  overview: (q) => http("GET", "/api/overview", { query: q }),
  missed: (q) => http("GET", "/api/analytics/missed", { query: q }),
  subgroups: (q) => http("GET", "/api/analytics/subgroups", { query: q }),
  diagnosisCombos: (q) => http("GET", "/api/analytics/diagnosis-combos", { query: q }),
  cohorts: (q) => http("GET", "/api/cohorts", { query: q }),
  profiles: () => http("GET", "/api/analytics/profiles"),
  factors: () => http("GET", "/api/analytics/factors"),
  modelInfo: () => http("GET", "/api/model-info"),
  staff: () => http("GET", "/api/staff"),
  // Patient registration (Milestone B/C)
  registerPatient: (body) => http("POST", "/api/patients/register", { body }),
  patientContact: (id, full) => http("GET", `/api/patients/${id}/contact`, { query: { full } }),
  updateContact: (id, body) => http("PATCH", `/api/patients/${id}/contact`, { body }),
  // Admin (Milestone A/C)
  adminAccounts: () => http("GET", "/api/admin/accounts"),
  adminCreateAccount: (body) => http("POST", "/api/admin/accounts", { body }),
  adminUpdateAccount: (id, body) => http("PATCH", `/api/admin/accounts/${id}`, { body }),
  adminAudit: (q) => http("GET", "/api/admin/audit", { query: q }),
};

/* ---------------- Mocks ---------------- */
const cache = new Map();
function load(name) {
  if (!cache.has(name)) {
    cache.set(name, fetch(`${MOCK_BASE}${name}.json`).then((r) => {
      if (!r.ok) throw new ApiError(r.status, `Mock ${name}.json missing`);
      return r.json();
    }).catch((e) => { cache.delete(name); throw e; }));
  }
  return cache.get(name);
}
// Add ?mockfail to the URL to make the next request fail with 502 (to see the error state).
let failNext = typeof location !== "undefined" && new URLSearchParams(location.search).has("mockfail");
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
async function mocked(fn) {
  await wait(MOCK_LATENCY_MS);
  if (failNext) { failNext = false; throw new ApiError(502); }
  return fn();
}
const clone = (x) => JSON.parse(JSON.stringify(x));

let records = null;
async function getRecords() {
  if (records) return records;
  const raw = await load("records");
  const { dicts, columns } = raw;
  const n = columns.id.length;
  records = new Array(n);
  for (let i = 0; i < n; i++) {
    const r = {};
    for (const k in columns) r[k] = dicts[k] ? dicts[k][columns[k][i]] : columns[k][i];
    records[i] = r;
  }
  return records;
}
const inRange = (r, from, to) => (!from || r.date >= from) && (!to || r.date <= to);
const mean = (a, f) => (a.length ? a.reduce((s, x) => s + f(x), 0) / a.length : null);
const rate = (a) => mean(a, (x) => x.y);

let store = null; // follow-ups, in memory
async function getStore() {
  if (!store) store = clone(await load("followups"));
  return store;
}
const pad2 = (n) => String(n).padStart(2, "0");
function todayIso() {
  const t = new Date();
  return `${t.getFullYear()}-${pad2(t.getMonth() + 1)}-${pad2(t.getDate())}`;
}
// Follow-up timestamps use the ACTUAL date and time (not the simulated discharge date).
function nowIso() {
  const t = new Date();
  return `${todayIso()}T${pad2(t.getHours())}:${pad2(t.getMinutes())}:${pad2(t.getSeconds())}`;
}
async function mockOperations() {
  const fus = await getStore();
  const n = (st) => fus.filter((f) => f.status === st).length;
  const now = nowIso();
  return { followups_assigned: n("assigned"), followups_in_progress: n("in_progress"), followups_done: n("done"),
    followups_total: fus.length, followups_overdue: fus.filter((f) => f.status !== "done" && f.due_at < now).length,
    registered_encounters: 0, registered_incomplete: 0, deleted_encounters: 0, as_of: now };
}
function addHours(iso, h) {
  const d = new Date(iso); d.setHours(d.getHours() + h);
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}:00`;
}

export function followupStatusLabel(fu) {
  if (!fu) return "Not started";
  if (fu.status === "done") return "Closed";
  const last = fu.events.find((e) => e.event_type !== "Created");
  return last ? last.event_type : "Assigned";
}

function groupShare(rows, all, key, limit) {
  const count = (arr) => arr.reduce((m, r) => m.set(r[key], (m.get(r[key]) || 0) + 1), new Map());
  const mc = count(rows), ac = count(all);
  let groups = [...ac.keys()].sort((a, b) => ac.get(b) - ac.get(a));
  let other = null;
  if (limit && groups.length > limit) {
    const rest = groups.slice(limit);
    groups = groups.slice(0, limit);
    other = { group: "All other", missed_n: rest.reduce((s, g) => s + (mc.get(g) || 0), 0), all_n: rest.reduce((s, g) => s + ac.get(g), 0) };
  }
  if (key === "age") groups.sort();
  const out = groups.map((g) => ({ group: g, missed_n: mc.get(g) || 0, all_n: ac.get(g) }));
  if (other) out.push(other);
  return out.map((g) => {
    const ms = rows.length ? g.missed_n / rows.length : 0;
    const as = all.length ? g.all_n / all.length : 0;
    return { ...g, missed_share: ms, all_share: as, ratio: as ? ms / as : null };
  });
}

// Signed-in demo account (mock mode only), used to mirror the API's ownership rules.
function mockAccount() {
  try { return JSON.parse(localStorage.getItem("rri.account")); } catch { return null; }
}
const mockIsAdmin = () => mockAccount()?.role === "Administrator";
const mockIsCoordinator = () => mockAccount()?.role === "Care Coordinator";
// Demo staff have no account records, so their access role follows the same job-title rule that
// `python -m backend.personnel bootstrap` uses for real accounts (nurse coordinators -> Care Coordinator).
const mockAccountRole = (s) => (s && s.role ? (/^(nurse|care) coordinator$/i.test(s.role) ? "Care Coordinator" : "Nurse") : null);
const mockCreatedBy = new Map();      // follow-up id -> username of the creator (demo session only)
const mockIsAssignee = (fu) => !!mockAccount()?.staff_id && fu.assigned_to === mockAccount().staff_id;
const mockIsCreator = (fu) => !!mockAccount() && mockCreatedBy.get(fu.id) === mockAccount().username;
// Mirrors check_assignee() in backend/main.py.
async function mockCheckAssignee(assignee) {
  const me = mockAccount();
  if (!assignee) {
    if (mockIsAdmin()) return;
    throw new ApiError(400, "Choose who will carry out this follow-up.");
  }
  if (me?.staff_id && assignee === me.staff_id) return;
  if (!mockIsAdmin() && !mockIsCoordinator()) throw new ApiError(403, "You can only assign follow-ups to yourself. A care coordinator or administrator can assign them to other people.");
  const s = (await load("staff")).find((x) => x.id === assignee);
  if (!s) throw new ApiError(400, "Unknown staff member.");
  if (!mockIsAdmin() && mockAccountRole(s) !== "Nurse") throw new ApiError(403, "Care Coordinators can assign follow-ups to nurses or to themselves.");
}

function cohortSummary(rows) {
  const tiers = { High: 0, Medium: 0, Low: 0 };
  rows.forEach((r) => { tiers[r.tier] += 1; });
  return { n: rows.length, readmission_rate: rate(rows), avg_risk: mean(rows, (r) => r.p), tier_counts: tiers };
}

const mock = {
  async worklist({ date, capacity, tier, diag_group } = {}) {
    date = date || SIM_TODAY;
    return mocked(async () => {
      const [wl, fus] = await Promise.all([load("worklist"), getStore()]);
      const day = wl[date] || [];
      const cap = Number(capacity) || 0;
      const byPred = new Map(fus.map((f) => [f.prediction_id, f]));
      let rows = day.map((r, i) => {
        const fu = byPred.get(r.prediction_id);
        return { ...r, rank: i + 1, followup_id: fu?.id || null, followup_status: followupStatusLabel(fu), source: "dataset" };
      });
      const summary = {
        discharges: rows.length,
        high: rows.filter((r) => r.tier === "High").length,
        within_capacity: Math.min(cap, rows.length),
        high_below_cutoff: rows.filter((r) => r.tier === "High" && r.rank > cap).length,
        assigned_within_capacity: rows.filter((r) => r.rank <= cap && r.followup_id).length,
        incomplete: 0,
      };
      if (tier) rows = rows.filter((r) => r.tier === tier);
      if (diag_group) rows = rows.filter((r) => r.diag_group === diag_group);
      // read_only mirrors the API's shape; mock mode has no server, so the page hides staff-only parts itself
      return { date, capacity: cap, summary, rows, read_only: false, today: todayIso(), simulated: true };
    });
  },

  async encounter(id) {
    return mocked(async () => {
      const [enc, fus] = await Promise.all([load("encounters"), getStore()]);
      const e = enc[String(id)];
      if (!e) throw new ApiError(404, "Encounter not found");
      const fu = fus.find((f) => f.prediction_id === e.prediction_id);
      return {
        ...clone(e), score_status: "scored", source: "dataset", deleted: null,
        permissions: { can_create_followup: true, can_assign_others: mockIsAdmin() || mockIsCoordinator(),
          can_reassign: !!fu && (mockIsAdmin() || (mockIsCoordinator() && mockIsCreator(fu) && fu.status !== "done")),
          can_log_followup: !!fu && fu.status !== "done" && (mockIsAdmin() || mockIsAssignee(fu)),
          can_delete_encounter: false, can_delete_patient: false, can_restore: false },
        followup: clone(fu || null),
      };
    });
  },

  async patient(id) {
    return mocked(async () => ({ patient_id: Number(id), deleted: false,
      encounters: clone((await load("patients"))[String(id)] || []).map((e) => ({ ...e, deleted: false })) }));
  },

  async createFollowup({ prediction_id, action_type, assigned_to, override_reason }) {
    return mocked(async () => {
      const [fus, enc] = await Promise.all([getStore(), load("encounters")]);
      if (fus.some((f) => f.prediction_id === prediction_id)) throw new ApiError(409, "A follow-up already exists for this discharge.");
      // Same assignment rules as the API (see mockCheckAssignee).
      const me = mockAccount();
      if (!assigned_to && !mockIsAdmin()) {
        assigned_to = me?.staff_id;
        if (!assigned_to) throw mockIsCoordinator() ? new ApiError(400, "Choose a nurse to carry out this follow-up.")
          : new ApiError(403, "Your account is not linked to a Personnel ID, so follow-ups cannot be assigned to you.");
      }
      await mockCheckAssignee(assigned_to || null);
      const e = enc[String(prediction_id)];
      const created = nowIso();
      const fu = {
        id: `f${String(fus.length + 1).padStart(3, "0")}${Date.now() % 1000}`,
        prediction_id, encounter_id: prediction_id, action_type, assigned_to,
        override_reason: override_reason || null, status: "assigned", created_at: created,
        due_at: addHours(created, DUE_HOURS[e?.tier] || 72),
        events: [{ event_type: "Created", note: override_reason ? `Changed from suggestion: ${override_reason}` : "", staff_id: me?.staff_id || null, at: created }],
      };
      if (me) mockCreatedBy.set(fu.id, me.username);
      fus.push(fu);
      return clone(fu);
    });
  },

  async updateFollowup(id, patch) {
    return mocked(async () => {
      const fu = (await getStore()).find((f) => f.id === id);
      if (!fu) throw new ApiError(404);
      patch = { ...patch };
      if ("assigned_to" in patch && patch.assigned_to === fu.assigned_to) delete patch.assigned_to;
      if (!mockIsAdmin()) {   // field-level rules, as in update_followup() in backend/main.py
        const assignee = mockIsAssignee(fu), delegator = mockIsCoordinator() && mockIsCreator(fu);
        if (!assignee && !delegator) throw new ApiError(403, "This follow-up is assigned to someone else.");
        const allowed = new Set([...(assignee ? ["status", "action_type", "override_reason", "due_at"] : []),
          ...(delegator ? ["assigned_to", "due_at"] : [])]);
        const extra = Object.keys(patch).filter((k) => !allowed.has(k));
        if (extra.includes("assigned_to")) throw new ApiError(403, "Only the care coordinator who created this follow-up, or an administrator, can reassign it.");
        if (extra.length) throw new ApiError(403, "Only the person this follow-up is assigned to can update its status or outcome.");
        if (fu.status === "done" && Object.entries(patch).some(([k, v]) => k !== "status" || v !== "done"))
          throw new ApiError(409, "This follow-up is closed. Ask an administrator if it needs to be reopened.");
      }
      if ("assigned_to" in patch) await mockCheckAssignee(patch.assigned_to || null);
      Object.assign(fu, patch);
      return clone(fu);
    });
  },

  async addEvent(id, { event_type, note }) {
    return mocked(async () => {
      const fu = (await getStore()).find((f) => f.id === id);
      if (!fu) throw new ApiError(404);
      if (mockAccount() && !mockIsAdmin() && !mockIsAssignee(fu)) throw new ApiError(403, "Only the person this follow-up is assigned to can log outcomes.");
      if (fu.status === "done") throw new ApiError(409, "This follow-up is already closed. Ask an administrator if it needs to be reopened.");
      if (!OUTCOME_EVENTS.includes(event_type)) throw new ApiError(422);
      fu.events.unshift({ event_type, note: note || "", staff_id: mockAccount()?.staff_id || null, at: nowIso() });
      fu.status = event_type === "Closed" ? "done" : "in_progress";
      return clone(fu);
    });
  },

  async followups({ assigned_to, status, scope } = {}) {
    return mocked(async () => {
      const [fus, enc] = await Promise.all([getStore(), load("encounters")]);
      const me = mockAccount();
      // Same scopes as GET /api/followups (no demo sign-in = everything, for the contract test).
      const visible = (f) => {
        if (!me || mockIsAdmin()) return true;
        if (!mockIsCoordinator()) return mockIsAssignee(f);
        if (scope === "mine") return mockIsAssignee(f);
        if (scope === "delegated") return mockIsCreator(f) && !mockIsAssignee(f);
        return mockIsAssignee(f) || mockIsCreator(f);
      };
      return fus
        .filter((f) => visible(f) && (!assigned_to || f.assigned_to === assigned_to) && (!status || f.status === status))
        .map((f) => {
          const e = enc[String(f.encounter_id)] || {};
          return { ...clone(f), last_event: followupStatusLabel(f), patient: { age_band: e.age_band, sex: e.sex, tier: e.tier, probability: e.probability, diag_group: e.diagnoses?.[0]?.group, discharge_date: e.discharge_date } };
        });
    });
  },

  async overview({ from, to }) {
    return mocked(async () => {
      const [all, info] = await Promise.all([getRecords(), load("model-info")]);
      const rows = all.filter((r) => inRange(r, from, to));
      const past = rows.filter((r) => r.date < SIM_TODAY);
      const contacted = past.filter((r) => r.fu === 1);
      const notContacted = past.filter((r) => r.fu !== 1);
      const highPast = past.filter((r) => r.tier === "High");
      const start = new Date(`${info.first_date}T00:00:00`);
      const weeks = new Map();
      rows.forEach((r) => {
        const w = Math.floor((new Date(`${r.date}T00:00:00`) - start) / 864e5 / 7);
        if (!weeks.has(w)) weeks.set(w, []);
        weeks.get(w).push(r);
      });
      const weekly = [...weeks.entries()].sort((a, b) => a[0] - b[0]).map(([w, rs]) => {
        const ws = new Date(start); ws.setDate(ws.getDate() + w * 7);
        return { week_start: ws.toISOString().slice(0, 10), n: rs.length, readmission_rate: rate(rs) };
      });
      const tiers = ["High", "Medium", "Low"].map((t) => {
        const rs = rows.filter((r) => r.tier === t);
        return { tier: t, n: rs.length, readmission_rate: rate(rs) };
      });
      return {
        from, to, n: rows.length, readmitted: rows.filter((r) => r.y).length, readmission_rate: rate(rows),
        high_share: rows.length ? tiers[0].n / rows.length : null,
        followups_completed: contacted.length,
        followups_eligible: past.filter((r) => r.tier !== "Low").length,
        contacted: { n: contacted.length, readmission_rate: rate(contacted) },
        not_contacted: { n: notContacted.length, readmission_rate: rate(notContacted) },
        high_contacted: { n: highPast.filter((r) => r.fu === 1).length, readmission_rate: rate(highPast.filter((r) => r.fu === 1)) },
        high_not_contacted: { n: highPast.filter((r) => r.fu !== 1).length, readmission_rate: rate(highPast.filter((r) => r.fu !== 1)) },
        weekly, tiers, simulated: ["dates", "follow-ups"],
        outcome_pending: 0, registered: 0, operations: await mockOperations(),
      };
    });
  },

  async missed({ from, to }) {
    return mocked(async () => {
      const all = (await getRecords()).filter((r) => inRange(r, from, to));
      const readm = all.filter((r) => r.y === 1);
      const missed = readm.filter((r) => r.tier === "Low");
      return {
        from, to, n: all.length, readmitted_n: readm.length, missed_n: missed.length,
        breakdowns: {
          age: groupShare(missed, readm, "age"),
          diag_group: groupShare(missed, readm, "dg"),
          discharge_destination: groupShare(missed, readm, "dest", 6),
        },
        cases: missed.sort((a, b) => b.p - a.p).map((r) => ({
          encounter_id: r.id, discharge_date: r.date, age_band: r.age, sex: r.sex, diag_group: r.dg,
          discharge_destination: r.dest, probability: r.p, prior_inpatient: r.inp, length_of_stay: r.los,
        })),
      };
    });
  },

  async subgroups({ group }) {
    return mocked(async () => {
      const s = await load("subgroups");
      return { group, overall: s.overall, rows: s.groups[group] || [] };
    });
  },

  async diagnosisCombos({ min_n = 0 } = {}) {
    return mocked(async () => ({ overall_rate: (await load("subgroups")).overall.readmission_rate, rows: (await load("diagnosis-combos")).filter((r) => r.n >= min_n) }));
  },

  async cohorts(f = {}) {
    return mocked(async () => {
      const all = await getRecords();
      const has = (arr, v) => !arr || !arr.length || arr.includes(v);
      const rows = all.filter((r) =>
        has(f.age, r.age) && has(f.diag_group, r.dg) && has(f.discharge_destination, r.dest) &&
        (f.prior_inpatient == null || f.prior_inpatient === "" ||
          (f.prior_inpatient === "2+" ? r.inp >= 2 : r.inp === Number(f.prior_inpatient))) &&
        (f.los_min == null || r.los >= f.los_min) && (f.los_max == null || r.los <= f.los_max) &&
        (f.meds_min == null || r.meds >= f.meds_min) && (f.meds_max == null || r.meds <= f.meds_max));
      return { cohort: cohortSummary(rows), everyone: cohortSummary(all) };
    });
  },

  calendar: () => mocked(async () => {
    const info = await load("model-info");
    return { today: todayIso(), now: nowIso(), sim_today: SIM_TODAY, first_date: info.first_date,
      latest_discharge_date: SIM_TODAY, outcome_window_days: 30 };
  }),
  followupStats: () => mocked(async () => ({ mine: null })),
  reference: () => mocked(() => { throw new ApiError(501); }),
  registerPatient: () => mocked(() => { throw new ApiError(501); }),
  deleteEncounter: () => mocked(() => { throw new ApiError(501); }),
  deletePatient: () => mocked(() => { throw new ApiError(501); }),
  // Demo mode only (no backend, sample data): any password is accepted. "admin" and "analyst"
  // give those roles; demo staff IDs s01-s05 get the access role their job title maps to
  // (see mockAccountRole: s01/s02 Care Coordinator, s03-s05 Nurse); anything else is a Care Coordinator (s01).
  login: ({ personnel_id, username, password } = {}) => mocked(async () => {
    const id = String(personnel_id || username || "").trim().toLowerCase();
    if (!id || !password) throw new ApiError(401, "Enter your Personnel ID and password.");
    const demo = /^s0[1-5]$/.test(id) ? (await load("staff")).find((s) => s.id === id) : null;
    const role = id === "admin" ? "Administrator" : id === "analyst" ? "Quality Improvement Analyst"
      : demo ? mockAccountRole(demo) : "Care Coordinator";
    const staffId = demo ? id : (role === "Care Coordinator" ? "s01" : null);
    return { token: "demo-token", account: { account_id: 0, staff_id: staffId, personnel_id: staffId || id, username: id,
      full_name: `Demo ${role}`, role, status: "active", is_verified: true } };
  }),
  logout: async () => ({ ok: true }),
  me: () => mocked(() => {
    const a = mockAccount(); if (a) return a;
    throw new ApiError(401);
  }),
  patientContact: () => mocked(() => { throw new ApiError(501); }),

  profiles: () => mocked(() => load("profiles")),
  factors: () => mocked(() => load("factors")),
  modelInfo: () => mocked(() => load("model-info")),
  staff: () => mocked(() => load("staff")),
  followupAssignees: () => mocked(async () => {
    const me = mockAccount()?.staff_id || null;
    return (await load("staff")).filter((s) => s.id === me || (mockIsAdmin() ? !!s.role : mockIsCoordinator() && mockAccountRole(s) === "Nurse"))
      .map((s) => ({ id: s.id, name: s.name, role: s.role, account_role: mockAccountRole(s), self: s.id === me }));
  }),

  // Mock-only helper: option lists for the cohort explorer
  async cohortOptions() {
    const all = await getRecords();
    const count = (k) => [...all.reduce((m, r) => m.set(r[k], (m.get(r[k]) || 0) + 1), new Map())].sort((a, b) => b[1] - a[1]).map(([v]) => v);
    return { age: count("age").sort(), diag_group: count("dg"), discharge_destination: count("dest").slice(0, 10) };
  },
};

// Exported so tests can exercise mock mode whatever USE_MOCKS says.
export const mockApi = mock;

export const api = USE_MOCKS ? mock : {
  ...live,
  cohortOptions: async () => ({
    age: ["[0-10)", "[10-20)", "[20-30)", "[30-40)", "[40-50)", "[50-60)", "[60-70)", "[70-80)", "[80-90)", "[90-100)"],
    diag_group: ["Circulatory", "Respiratory", "Digestive", "Diabetes", "Injury", "Musculoskeletal", "Genitourinary", "Neoplasms", "Other"],
    discharge_destination: ["Home", "Home with home health", "Skilled nursing facility", "Short-term hospital", "Rehabilitation facility", "Other inpatient care"],
  }),
};
