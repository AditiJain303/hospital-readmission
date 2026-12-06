// Small app state. localStorage holds per-viewer conveniences and the session token;
// every read/write is wrapped so blocked storage never breaks the app.
import { DEFAULT_CAPACITY } from "./config.js";

function read(key, fallback) {
  try { const v = localStorage.getItem(key); return v == null ? fallback : JSON.parse(v); } catch { return fallback; }
}
function write(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* storage blocked: fine */ }
}
function remove(...keys) {
  try { keys.forEach((k) => localStorage.removeItem(k)); } catch { /* ignore */ }
}

const listeners = new Set();

export const CLINICAL_ROLES = ["Administrator", "Nurse", "Care Coordinator"];

export const state = {
  token: read("rri.token", null),
  account: read("rri.account", null),  // {account_id, staff_id, personnel_id, username, full_name, role, ...}
  get role() {
    const r = this.account?.role;
    if (r === "Quality Improvement Analyst") return "analyst";
    if (CLINICAL_ROLES.includes(r)) return "coordinator";
    return null;
  },
  // The Personnel ID used for follow-up assignment. null when the account has none
  // (e.g. an administrator or analyst) - never a made-up default.
  get staffId() { return this.account?.staff_id || null; },
  get isAdmin() { return this.account?.role === "Administrator"; },
  get isClinical() { return CLINICAL_ROLES.includes(this.account?.role); },
  get canAssignOthers() { return ["Administrator", "Care Coordinator"].includes(this.account?.role); },
  capacity: read("rri.capacity", DEFAULT_CAPACITY),
  worklistDate: null,            // null = let the server pick the latest discharge day
  calendar: null,                // {today, now, sim_today, first_date, latest_discharge_date}
  opened: new Set(),             // patients reviewed this session
};

export function setAuth(token, account) {
  state.token = token;
  state.account = account;
  if (token) {
    write("rri.token", token);
    write("rri.account", account);
  } else {
    remove("rri.token", "rri.account", "rri.role");
  }
  emit("auth");
}

export function clearAuth() {
  if (state.token || state.account) setAuth(null, null);
}

/** Confirm a stored session is still valid (expired/revoked tokens are dropped). */
export async function validateSession(api) {
  if (!state.token) return null;
  try {
    const me = await api.me();
    state.account = me;
    write("rri.account", me);
    return me;
  } catch (err) {
    if (err?.status === 401 || err?.status === 403) clearAuth();
    return null;     // network trouble: keep the token, pages will retry
  }
}

export async function loadCalendar(api, force = false) {
  if (state.calendar && !force) return state.calendar;
  try { state.calendar = await api.calendar(); } catch { /* pages fall back to the browser date */ }
  return state.calendar;
}

export function todayIso() {
  if (state.calendar?.today) return state.calendar.today;
  const t = new Date();
  return `${t.getFullYear()}-${String(t.getMonth() + 1).padStart(2, "0")}-${String(t.getDate()).padStart(2, "0")}`;
}

export function setRole(role) {
  // Remember which workspace the user picked (picker.js / role switching).
  state._pickedRole = role;
  if (role) write("rri.pickedRole", role); else remove("rri.pickedRole");
}

export function getPickedRole() {
  return state._pickedRole ?? read("rri.pickedRole", null);
}

export function setCapacity(n) {
  state.capacity = n;
  write("rri.capacity", n);
  emit("capacity");
}
export function setStaff() { /* no-op: the Personnel ID comes from the signed-in account */ }

export function on(fn) { listeners.add(fn); return () => listeners.delete(fn); }
export function emit(topic, detail) { listeners.forEach((fn) => fn(topic, detail)); }

// Data changed somewhere (registration, follow-up, deletion): dashboards refetch.
export function dataChanged(what) { emit("data", what); }
