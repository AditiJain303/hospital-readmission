import { api } from "../../api.js";
import { state } from "../../state.js";
import { esc, dateTime } from "../../format.js";
import { icons, toast, errorState, skeleton } from "../../components/states.js";
import { statStrip } from "../../components/statBlock.js";
import { requireSignIn } from "../../components/signIn.js";

const ROLES = ["Administrator", "Nurse", "Care Coordinator", "Quality Improvement Analyst"];
const ROLE_NOTE = {
  Administrator: "Everything below, plus personnel management, deleted-record review and the audit log",
  "Care Coordinator": "Worklist, registration, assigns follow-ups to anyone, own follow-ups",
  Nurse: "Worklist, registration, takes follow-ups for themselves, own follow-ups",
  "Quality Improvement Analyst": "Analytics and read-only patient panels",
};

export async function render(main) {
  main.innerHTML = `
    <header class="page-head">
      <div class="page-head__text">
        <h1>Personnel &amp; roles</h1>
        <p>Who can sign in, their role, certification and follow-up assignments. Passwords are never shown, only replaced.</p>
      </div>
    </header>
    <div data-body></div>`;
  const body = main.querySelector("[data-body]");
  if (!requireSignIn(body, state.account, { title: "Administrator sign in", allowedRoles: ["Administrator"],
    deniedText: "Only administrators can manage personnel." })) return;

  body.innerHTML = `
    <div class="section" data-stats></div>
    <div class="section table-wrap"><div data-list></div></div>
    <div class="section grid-2" style="gap:24px;align-items:start">
      <div class="panel panel--pad">
        <h3>Add personnel</h3>
        <form novalidate data-create>
          <div class="grid-2" style="gap:12px">
            <div class="field"><label for="sa-user">Username</label><input id="sa-user" class="input" autocomplete="off"></div>
            <div class="field"><label for="sa-name">Full name</label><input id="sa-name" class="input" autocomplete="off"></div>
            <div class="field"><label for="sa-role">Role</label>
              <select id="sa-role" class="select">${ROLES.map((r) => `<option${r === "Nurse" ? " selected" : ""}>${r}</option>`).join("")}</select></div>
            <div class="field"><label for="sa-staff">Personnel ID</label><select id="sa-staff" class="select"></select></div>
            <div class="field" data-job><label for="sa-job">Job title</label><input id="sa-job" class="input" placeholder="e.g. Ward nurse"></div>
            <div class="field"><label for="sa-email">Email <span class="muted">(optional)</span></label><input id="sa-email" class="input" type="email"></div>
            <div class="field"><label for="sa-pass">Temporary password</label><input id="sa-pass" class="input" type="password" autocomplete="new-password"></div>
          </div>
          <p class="small muted">At least 10 characters with a letter and a digit. Ask the person to change it after signing in.</p>
          <label class="small"><input type="checkbox" data-verify checked> Certified and active now</label>
          <div class="field-error" data-create-err role="alert" aria-live="polite"></div>
          <div style="margin-top:12px"><button class="btn btn--primary" type="submit">Create account</button></div>
        </form>
      </div>
      <div class="panel panel--pad"><h3>Roles</h3>
        <dl class="facts" style="grid-template-columns:1fr">${ROLES.map((r) => `<div><dt>${esc(r)}</dt><dd class="small">${esc(ROLE_NOTE[r])}</dd></div>`).join("")}</dl>
      </div>
    </div>`;
  const listEl = body.querySelector("[data-list]");
  const form = body.querySelector("[data-create]");
  const $ = (s) => body.querySelector(s);
  let data = null;

  async function load() {
    skeleton(listEl, 6, 6);
    try { data = await api.adminPersonnel(); } catch (err) { return errorState(listEl, err, load); }
    const accts = data.accounts;
    const by = data.followups_by_status || {};
    $("[data-stats]").innerHTML = statStrip([
      { label: "Accounts", value: String(accts.length), context: `${accts.filter((a) => a.status === "active" && a.is_verified).length} active and certified` },
      { label: "Open follow-ups", value: String((by.assigned || 0) + (by.in_progress || 0)), context: `${by.done || 0} completed` },
      { label: "Staff without an account", value: String(data.unlinked_staff.length), warn: data.unlinked_staff.length > 0,
        context: data.unlinked_staff.map((s) => s.staff_id).join(", ") || "Everyone can sign in" },
      { label: "Follow-ups nobody can sign in for", value: String(data.followups_without_account), warn: data.followups_without_account > 0,
        context: "Unassigned or assigned to staff without an account" },
    ]);
    $("#sa-staff").innerHTML = `<option value="">None (admin / analyst)</option><option value="__new" selected>Create a new Personnel ID</option>` +
      data.unlinked_staff.map((s) => `<option value="${esc(s.staff_id)}">${esc(s.staff_id)} · ${esc(s.name)}${s.role ? ` (${esc(s.role)})` : ""}</option>`).join("");
    syncJob();
    listEl.innerHTML = `
      <table class="mini-table personnel-table">
        <thead><tr><th>Personnel ID</th><th>Name</th><th>Role</th><th>Job title</th><th>Status</th><th>Follow-ups<br><span class="muted small">open / done</span></th><th>Last sign-in</th><th></th></tr></thead>
        <tbody>${accts.map((a) => `
          <tr data-aid="${a.account_id}">
            <td class="tabular"><b>${esc(a.personnel_id)}</b>${a.staff_id && a.username !== a.staff_id ? `<div class="small muted">${esc(a.username)}</div>` : ""}</td>
            <td>${esc(a.full_name)}</td>
            <td><select class="select select--sm" data-role aria-label="Role for ${esc(a.full_name)}"${a.account_id === state.account.account_id ? " disabled" : ""}>
              ${ROLES.map((r) => `<option${r === a.role ? " selected" : ""}>${r}</option>`).join("")}</select></td>
            <td class="small">${esc(a.job_title || "—")}</td>
            <td>${a.status === "active" && a.is_verified ? '<span class="badge badge--done">Certified</span>'
              : !a.is_verified ? '<span class="badge badge--warn">Not certified</span>' : `<span class="badge badge--muted">${esc(a.status)}</span>`}
              ${a.locked_until ? '<span class="badge badge--warn">Locked</span>' : ""}</td>
            <td class="tabular">${a.staff_id ? `${a.assignments.open} / ${a.assignments.done}` : '<span class="muted">—</span>'}</td>
            <td class="small muted">${a.last_login_at ? esc(dateTime(a.last_login_at)) : "Never"}</td>
            <td class="row-actions">
              ${a.account_id === state.account.account_id ? '<span class="small muted">You</span>' : `
              ${!a.is_verified ? '<button class="btn btn--sm" data-verify-one>Certify</button>' : ""}
              ${a.status === "active" ? '<button class="btn btn--sm" data-suspend>Suspend</button>' : '<button class="btn btn--sm" data-activate>Activate</button>'}`}
              <button class="btn btn--sm" data-reset>Set password</button>
            </td>
          </tr>`).join("")}</tbody>
      </table>`;
    icons();
    listEl.querySelectorAll("tr[data-aid]").forEach((tr) => {
      const id = +tr.dataset.aid;
      const act = (patch, msg) => api.adminUpdateAccount(id, patch).then(() => { toast(msg); load(); }).catch((ex) => toast(ex.message));
      tr.querySelector("[data-role]")?.addEventListener("change", (e) => act({ role: e.target.value }, "Role updated."));
      tr.querySelector("[data-suspend]")?.addEventListener("click", () => act({ status: "suspended" }, "Account suspended and signed out."));
      tr.querySelector("[data-activate]")?.addEventListener("click", () => act({ status: "active" }, "Account activated."));
      tr.querySelector("[data-verify-one]")?.addEventListener("click", () => act({ is_verified: true, status: "active" }, "Account certified."));
      tr.querySelector("[data-reset]").addEventListener("click", () => resetPassword(id, tr.children[1].textContent));
    });
  }

  function syncJob() { $("[data-job]").hidden = $("#sa-staff").value !== "__new"; }
  $("#sa-staff").addEventListener("change", syncJob);
  $("#sa-role").addEventListener("change", () => {
    const clinical = $("#sa-role").value !== "Quality Improvement Analyst";
    if (!clinical) $("#sa-staff").value = "";
    syncJob();
  });

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const err = $("[data-create-err]");
    err.textContent = "";
    const staffSel = $("#sa-staff").value;
    if (staffSel === "__new" && !$("#sa-job").value.trim()) { err.textContent = "Give a job title for the new Personnel ID."; return; }
    const verify = form.querySelector("[data-verify]").checked;
    const btn = form.querySelector("[type=submit]");
    btn.disabled = true;
    try {
      const acct = await api.adminCreateAccount({
        username: $("#sa-user").value.trim(), full_name: $("#sa-name").value.trim(), role: $("#sa-role").value,
        password: $("#sa-pass").value, email: $("#sa-email").value.trim() || null,
        staff_id: staffSel && staffSel !== "__new" ? staffSel : null,
        new_staff_job_title: staffSel === "__new" ? $("#sa-job").value.trim() : null,
        status: verify ? "active" : "pending", is_verified: verify,
      });
      toast(`Account created. Personnel ID: ${acct.personnel_id}.`);
      form.reset();
      load();
    } catch (ex) {
      err.textContent = ex.message;
    } finally { btn.disabled = false; }
  });

  await load();
}

function resetPassword(accountId, name) {
  const dlg = document.createElement("dialog");
  dlg.className = "dialog";
  dlg.innerHTML = `<form class="dialog__body" novalidate>
      <h2>Set a new password for ${esc(name)}</h2>
      <p>Their current password is never shown. Setting a new one signs them out everywhere and unlocks the account.</p>
      <div class="field" style="margin-top:12px"><label for="rp-1">New password</label><input id="rp-1" class="input" type="password" autocomplete="new-password"></div>
      <div class="field" style="margin-top:12px"><label for="rp-2">Repeat</label><input id="rp-2" class="input" type="password" autocomplete="new-password"></div>
      <div class="field-error" data-err role="alert" aria-live="polite" style="margin-top:8px"></div>
      <div class="dialog__actions" style="margin-top:16px;border-top:none;padding:0">
        <button type="button" class="btn" data-cancel>Cancel</button><button type="submit" class="btn btn--primary">Set password</button></div>
    </form>`;
  document.body.appendChild(dlg);
  dlg.showModal();
  dlg.querySelector("[data-cancel]").addEventListener("click", () => dlg.close());
  dlg.addEventListener("close", () => dlg.remove());
  dlg.querySelector("form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const a = dlg.querySelector("#rp-1").value, b = dlg.querySelector("#rp-2").value;
    const err = dlg.querySelector("[data-err]");
    if (a !== b) { err.textContent = "The passwords don't match."; return; }
    try { await api.adminResetPassword(accountId, a); dlg.close(); toast("Password set. They have been signed out."); }
    catch (ex) { err.textContent = ex.message; }
  });
}
