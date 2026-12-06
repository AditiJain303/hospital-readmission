// Runs the frontend's mock API in Node and dumps every call's output, for comparison with the backend.
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
const FRONT = process.argv[2];
globalThis.fetch = async (url) => {
  const p = join(FRONT, String(url));
  const body = readFileSync(p, "utf8");
  return { ok: true, status: 200, json: async () => JSON.parse(body) };
};
// Always exercise mock mode, whatever USE_MOCKS is set to in config.js
const { mockApi: api } = await import(pathToFileURL(join(FRONT, "js", "api.js")).href);
const wl = JSON.parse(readFileSync(join(FRONT, "mock", "worklist.json"), "utf8"));
const dates = Object.keys(wl);
const date = dates[dates.length - 1], pastDate = dates[dates.length - 2];
const encId = wl[pastDate][0].encounter_id;
const enc = await api.encounter(encId);
const out = {
  meta: { date, pastDate, encId, patientId: enc.patient_id },
  worklist: await api.worklist({ date, capacity: 30 }),
  worklist_filtered: await api.worklist({ date: pastDate, capacity: 20, tier: "High" }),
  encounter: enc,
  patient: await api.patient(enc.patient_id),
  followups: await api.followups({}),
  overview: await api.overview({}),
  overview_range: await api.overview({ from: "2026-10-01", to: "2026-10-31" }),
  missed: await api.missed({}),
  subgroups_age: await api.subgroups({ group: "age" }),
  subgroups_race: await api.subgroups({ group: "race" }),
  combos: await api.diagnosisCombos({ min_n: 100 }),
  cohorts: await api.cohorts({ age: ["[70-80)"], diag_group: ["Circulatory"], prior_inpatient: "2+", los_min: 3 }),
  profiles: await api.profiles(), factors: await api.factors(),
  model_info: await api.modelInfo(), staff: await api.staff(),
};
writeFileSync(process.argv[3], JSON.stringify(out));
console.log("dumped", Object.keys(out).length, "calls; date", date);
