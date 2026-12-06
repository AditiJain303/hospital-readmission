// Hash router: #/            -> role picker
//              #/<role>/<page>[/<param>]
import { state, setRole, on, loadCalendar, CLINICAL_ROLES } from "./state.js";
import { requireSignIn } from "./components/signIn.js";
import { renderHeader, ROLES } from "./components/header.js";
import { renderTabs, NAV } from "./components/tabs.js";
import { closeDrawer } from "./components/drawer.js";
import { icons } from "./components/states.js";
import { api } from "./api.js";

const PAGES = {
  "coordinator/worklist": () => import("./pages/coordinator/worklist.js"),
  "coordinator/patient": () => import("./pages/coordinator/patient.js"),
  "coordinator/followups": () => import("./pages/coordinator/followups.js"),
  "coordinator/register": () => import("./pages/coordinator/register.js"),
  "coordinator/admin-staff": () => import("./pages/coordinator/adminStaff.js"),
  "coordinator/admin-audit": () => import("./pages/coordinator/adminAudit.js"),
  "coordinator/admin-deleted": () => import("./pages/coordinator/adminDeleted.js"),
  "analyst/overview": () => import("./pages/analyst/overview.js"),
  "analyst/missed": () => import("./pages/analyst/missed.js"),
  "analyst/subgroups": () => import("./pages/analyst/subgroups.js"),
  "analyst/patterns": () => import("./pages/analyst/patterns.js"),
  "analyst/patient": () => import("./pages/coordinator/patient.js"),
};
const TITLES = {
  worklist: "General worklist", followups: "My follow-ups", patient: "Patient",
  overview: "Overview", missed: "Missed readmissions", subgroups: "Subgroups & fairness", patterns: "Patterns",
  register: "Add new patient", "admin-staff": "Personnel & roles", "admin-audit": "Audit log",
  "admin-deleted": "Deleted records",
};

let cleanup = null;
let renderId = 0;

// Signing in or out (including a session that expired) re-renders the current page,
// so embedded sign-in forms are swapped for the user's data and vice versa.
on((topic) => {
  if (topic !== "auth") return;
  // An analyst who signs in from the (read-only) worklist goes to their own section.
  if (isAnalyst() && parse().role === "coordinator") return navigate(ROLES.analyst.home);
  route();
});

// Who may open which section (the backend enforces the same rules on every API call):
//   Care Coordinator section: Administrator, Nurse, Care Coordinator. Guests and analysts: worklist only, read-only.
//   Quality Improvement Analysis section: Quality Improvement Analyst only.
const isAnalyst = () => state.account?.role === "Quality Improvement Analyst";
const isClinical = () => CLINICAL_ROLES.includes(state.account?.role);
// Keep "today" correct if the app stays open past midnight.
document.addEventListener("visibilitychange", () => { if (!document.hidden) loadCalendar(api, true); });

export function parse(hash = location.hash) {
  const parts = hash.replace(/^#\/?/, "").split("/").filter(Boolean);
  return { role: parts[0] || null, page: parts[1] || null, param: parts[2] || null };
}

export function navigate(hash) {
  if (location.hash === hash) route(); else location.hash = hash;
}

export async function route() {
  const id = ++renderId;
  closeDrawer();
  if (typeof cleanup === "function") { try { cleanup(); } catch { /* ignore */ } }
  cleanup = null;
  const app = document.getElementById("app");
  let { role, page, param } = parse();

  // Legacy patient route: #/patient/:id -> coordinator patient view
  // parse() gives role="patient", page="<id>", param=null for "#/patient/12345"
  if (role === "patient") {
    if (page) return navigate(`#/coordinator/patient/${page}`);
    return navigate("#/coordinator/worklist");
  }

  // No global login gate — unauthenticated users reach all pages freely.
  // The register page handles its own contextual auth modal.

  if (!role || location.hash === "#/login" || location.hash === "#/") {
    // Root / stale #/login: show the role picker so users can choose their workspace.
    // If already signed in as Analyst, skip the picker and go straight to their home.
    route.visited = true;
    if (isAnalyst()) return navigate(ROLES.analyst.home);
    if (isClinical()) return navigate(ROLES.coordinator.home);
    // All other users (unauthenticated, Coordinator, Nurse, Admin) see the picker.
    const { renderPicker } = await import("./pages/picker.js");
    document.title = "Choose your workspace · Vita-Care Bridge";
    renderPicker(app);
    icons();
    return;
  }
  route.visited = true;
  if (!ROLES[role]) return navigate("#/");
  if (!page || !PAGES[`${role}/${page}`]) return navigate(ROLES[role].home);
  if (role === "analyst" && isClinical()) return navigate(ROLES.coordinator.home);
  if (role === "coordinator" && isAnalyst() && page !== "worklist") {
    return navigate(page === "patient" && param ? `#/analyst/patient/${param}` : ROLES.coordinator.home);
  }

  app.innerHTML = `<div id="hdr"></div><div id="tabs"></div><main id="main" class="page" tabindex="-1"></main>
    <footer class="app-footer" id="app-footer"></footer>`;
  renderHeader(app.querySelector("#hdr"), role);
  const tabPage = NAV[role].some((t) => t.page === page) ? page : null;
  renderTabs(app.querySelector("#tabs"), role, tabPage);
  document.title = `${TITLES[page]} · Vita-Care Bridge`;
  footer(app.querySelector("#app-footer"));

  const main = app.querySelector("#main");
  if (role === "analyst" && !isAnalyst()) {        // guest: sign in first (no analysis data is fetched)
    requireSignIn(main, null, { title: "Quality Improvement Analyst sign in",
      intro: "The Quality Improvement Analysis section is limited to signed-in quality improvement analysts.",
      allowedRoles: ["Quality Improvement Analyst"] });
    icons();
    return;
  }
  const mod = await PAGES[`${role}/${page}`]();
  if (id !== renderId) return;
  cleanup = await mod.render(main, { role, page, param });
  icons();
  if (route.focusMain) main.focus({ preventScroll: true });
  route.focusMain = true;
}

let modelInfo = null;
export async function getModelInfo() {
  if (!modelInfo) modelInfo = await api.modelInfo().catch(() => null);
  return modelInfo;
}
export function disclaimer(info) {
  return "Vita-Care Bridge";
}
async function footer(el) {
  const info = await getModelInfo();
  el.textContent = disclaimer(info);
}
