import { api } from "../../api.js";
import { state } from "../../state.js";
import { esc } from "../../format.js";
import { icons, errorState, skeleton } from "../../components/states.js";
import { requireSignIn } from "../../components/signIn.js";

export async function render(main) {
  if (state.account?.role !== "Administrator") {
    main.innerHTML = `<header class="page-head"><div class="page-head__text"><h1>Audit log</h1></div></header><div data-gate></div>`;
    requireSignIn(main.querySelector("[data-gate]"), state.account, { title: "Administrator sign in",
      allowedRoles: ["Administrator"], deniedText: "Only administrators can view the audit trail." });
    return;
  }

  main.innerHTML = `
    <header class="page-head">
      <div class="page-head__text">
        <h1>Audit log</h1>
        <p>Append-only record of logins, staff lifecycle, patient and phone changes, predictions and follow-ups. Entries can never be edited or deleted.</p>
      </div>
    </header>
    <div class="band controls" role="group" aria-label="Audit filters">
      <div class="field"><label for="au-action">Action</label>
        <select id="au-action" class="select" style="width:200px">
          <option value="">All actions</option>
          ${["login.success", "login.failure", "login.locked", "logout", "account.create", "account.update",
             "account.verify", "account.status_change", "patient.create", "patient.update",
             "patient.phone.update", "patient.phone.access", "prediction.run", "prediction.incomplete",
             "followup.create", "followup.update", "followup.event", "account.password_reset",
             "account.password_change", "encounter.delete", "encounter.restore", "patient.delete",
             "patient.restore", "access.denied"].map(a => `<option>${a}</option>`).join("")}
        </select></div>
      <div class="field"><label for="au-actor">Actor (username)</label>
        <input id="au-actor" class="input" placeholder="Filter by username" style="width:200px"></div>
      <div class="field"><label for="au-limit">Rows</label>
        <select id="au-limit" class="select" style="width:110px">
          <option>100</option><option>250</option><option>500</option>
        </select></div>
      <div class="field"><label>&nbsp;</label><button class="btn btn--primary" data-apply>Apply</button></div>
    </div>
    <div class="section table-wrap"><div data-list></div></div>`;

  const listEl = main.querySelector("[data-list]");
  let timer = null;

  async function load() {
    skeleton(listEl, 10, 6);
    const q = {
      limit: +main.querySelector("#au-limit").value || 100,
    };
    const action = main.querySelector("#au-action").value;
    const actor = main.querySelector("#au-actor").value.trim();
    if (action) q.action = action;
    if (actor) q.actor = actor;
    let rows;
    try {
      rows = await api.adminAudit(q);
    } catch (err) {
      return errorState(listEl, err, load);
    }
    if (!rows.length) {
      listEl.innerHTML = '<p class="muted">No audit entries match these filters.</p>';
      return;
    }
    listEl.innerHTML = `
      <table class="mini-table audit-table">
        <colgroup><col style="width:20%"><col style="width:18%"><col style="width:22%"><col style="width:24%"><col style="width:16%"></colgroup>
        <thead><tr><th>When (UTC)</th><th>Actor</th><th>Role</th><th>Action</th><th>IP</th></tr></thead>
        <tbody>
          ${rows.map(r => `
            <tr>
              <td class="small tabular">${esc((r.at || "").replace("T", " ").slice(0, 19))}</td>
              <td>${esc(r.actor_username || "—")}</td>
              <td class="small muted">${esc(r.actor_role || "")}</td>
              <td><span class="badge ${r.action.startsWith("login.success") || r.action === "account.create" ? "badge--done" : r.action.includes("failure") || r.action.includes("locked") ? "badge--muted" : "badge--info"}">${esc(r.action)}</span></td>
              <td class="small muted">${esc(r.ip || "—")}</td>
            </tr>`).join("")}
        </tbody>
      </table>`;
    icons();
  }

  const apply = () => { clearTimeout(timer); timer = setTimeout(load, 120); };
  main.querySelector("[data-apply]").addEventListener("click", load);
  main.querySelector("#au-action").addEventListener("change", load);
  main.querySelector("#au-actor").addEventListener("input", apply);
  await load();
  return () => clearTimeout(timer);
}
