import { state, CLINICAL_ROLES } from "../state.js";

export const NAV = {
  coordinator: [
    { page: "worklist", label: "General worklist" },
    { page: "register", label: "Add new patient" },
    { page: "followups", label: "My follow-ups" },
  ],
  analyst: [
    { page: "overview", label: "Overview" },
    { page: "missed", label: "Missed readmissions" },
    { page: "subgroups", label: "Subgroups & fairness" },
    { page: "patterns", label: "Patterns" },
  ],
};

export function renderTabs(el, role, page) {
  let nav = NAV[role];
  const acctRole = state.account?.role;
  // Only show what the signed-in role may use: guests/analysts see just the read-only worklist
  // in the coordinator section; the analysis tabs are for analysts only.
  if (role === "coordinator" && !CLINICAL_ROLES.includes(acctRole)) nav = nav.filter((t) => t.page === "worklist");
  if (role === "analyst" && acctRole !== "Quality Improvement Analyst") nav = [];
  if (role === "coordinator" && state.account?.role === "Administrator") {
    nav = [...NAV.coordinator, { page: "admin-staff", label: "Personnel" }, { page: "admin-deleted", label: "Deleted records" },
      { page: "admin-audit", label: "Audit log" }];
  }
  el.innerHTML = `<nav class="app-tabs" aria-label="Workspace">
    <div class="app-tabs__inner">${nav.map((t) =>
      `<a href="#/${role}/${t.page}"${t.page === page ? ' aria-current="page"' : ""}>${t.label}</a>`).join("")}
    </div></nav>`;
}
