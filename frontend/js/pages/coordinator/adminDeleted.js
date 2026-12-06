import { api } from "../../api.js";
import { state, dataChanged } from "../../state.js";
import { esc, dateTime, dateMed } from "../../format.js";
import { icons, toast, errorState, skeleton } from "../../components/states.js";
import { tierBadge } from "../../components/tierBadge.js";
import { requireSignIn } from "../../components/signIn.js";

export async function render(main) {
  main.innerHTML = `
    <header class="page-head">
      <div class="page-head__text">
        <h1>Deleted records</h1>
        <p>Patients and encounters removed by personnel. Deletion only hides them from worklists, follow-up lists and live analytics; predictions, follow-ups and the audit trail are kept, so anything here can be restored.</p>
      </div>
    </header>
    <div data-body></div>`;
  const body = main.querySelector("[data-body]");
  if (!requireSignIn(body, state.account, { title: "Administrator sign in", allowedRoles: ["Administrator"],
    deniedText: "Only administrators can review and restore deleted records." })) return;

  async function load() {
    skeleton(body, 6, 5);
    let d;
    try { d = await api.adminDeleted(); } catch (err) { return errorState(body, err, load); }
    const encs = d.encounters.filter((e) => e.deleted_via === "encounter");
    body.innerHTML = `
      <section class="section"><h2 class="section-head">Patient profiles (${d.patients.length})</h2>
        ${d.patients.length ? `<table class="mini-table"><thead><tr><th>Patient</th><th>Name</th><th>Encounters hidden</th><th>Deleted</th><th>By</th><th>Reason</th><th></th></tr></thead><tbody>
          ${d.patients.map((p) => `<tr><td class="tabular">${esc(p.patient_nbr)}</td><td>${esc(p.full_name || "—")}</td>
            <td class="tabular">${esc(p.encounters_hidden)}</td><td class="small">${esc(dateTime(p.deleted_at))}</td>
            <td class="small">${esc(p.deleted_by || "—")}</td><td class="small">${esc(p.delete_reason || "—")}</td>
            <td><button class="btn btn--sm" data-rp="${esc(p.patient_nbr)}"><i data-lucide="archive-restore"></i>Restore profile</button></td></tr>`).join("")}
          </tbody></table>` : '<p class="muted">No deleted patient profiles.</p>'}
      </section>
      <section class="section"><h2 class="section-head">Individually deleted encounters (${encs.length})</h2>
        ${encs.length ? `<table class="mini-table"><thead><tr><th>Encounter</th><th>Patient</th><th>Source</th><th>Discharge</th><th>Tier</th><th>Deleted</th><th>By</th><th>Reason</th><th></th></tr></thead><tbody>
          ${encs.map((e) => `<tr><td class="tabular"><a href="#/coordinator/patient/${esc(e.encounter_id)}">${esc(e.encounter_id)}</a></td>
            <td class="tabular">${esc(e.patient_nbr)}</td><td class="small">${e.source === "registered" ? "Registered" : "Historical dataset"}</td>
            <td class="small">${e.discharge_date ? esc(dateMed(e.discharge_date)) : "—"}</td><td>${e.risk_tier ? tierBadge(e.risk_tier) : "—"}</td>
            <td class="small">${esc(dateTime(e.deleted_at))}</td><td class="small">${esc(e.deleted_by || "—")}</td>
            <td class="small">${esc(e.delete_reason || "—")}</td>
            <td><button class="btn btn--sm" data-re="${esc(e.encounter_id)}"><i data-lucide="archive-restore"></i>Restore</button></td></tr>`).join("")}
          </tbody></table>` : '<p class="muted">No individually deleted encounters.</p>'}
      </section>`;
    icons();
    const restore = (fn, msg) => fn().then(() => { toast(msg); dataChanged("records"); load(); }).catch((ex) => toast(ex.message));
    body.querySelectorAll("[data-rp]").forEach((b) => b.addEventListener("click", () =>
      restore(() => api.restorePatient(b.dataset.rp), `Patient ${b.dataset.rp} restored with their encounters.`)));
    body.querySelectorAll("[data-re]").forEach((b) => b.addEventListener("click", () =>
      restore(() => api.restoreEncounter(b.dataset.re), `Encounter ${b.dataset.re} restored.`)));
  }
  await load();
}
