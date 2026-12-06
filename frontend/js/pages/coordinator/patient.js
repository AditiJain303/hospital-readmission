import { api, followupStatusLabel } from "../../api.js";
import { state, emit, dataChanged, CLINICAL_ROLES } from "../../state.js";
import { SUGGESTED_ACTIONS, ACTION_TYPES, OUTCOME_EVENTS } from "../../config.js";
import { esc, pct, ageLabel, sexLabel, dateMed, dateTime } from "../../format.js";
import { tierBadge } from "../../components/tierBadge.js";
import { skeleton, errorState, icons, toast } from "../../components/states.js";
import { confirmWithReason } from "../../components/dialog.js";
import { requireSignIn } from "../../components/signIn.js";

const POS = ["Primary", "Secondary", "Additional"];
const A1C = { ">8": "Above 8%", ">7": "7–8%", Norm: "Normal (below 7%)" };
const GLU = { ">300": "Above 300 mg/dL", ">200": "200–300 mg/dL", Norm: "Normal" };

let staffCache = null;
// Staff names are for clinical personnel only (the API returns 403 to anyone else).
const getStaff = async () => (CLINICAL_ROLES.includes(state.account?.role) ? (staffCache ||= await api.staff()) : []);
// Who the signed-in person may assign follow-ups to. The API decides (per role, active accounts
// only), so it is fetched fresh rather than cached.
const getAssignees = () => (CLINICAL_ROLES.includes(state.account?.role) ? api.followupAssignees() : Promise.resolve([]));

/** Renders the patient panel into `el`. Used by the drawer and the full page. */
export async function renderPatient(el, id, { readOnly = false, onChange, onDeleted } = {}) {
  if (!requireSignIn(el, state.account, { title: "Sign in to view this patient",
    intro: "Patient details are only shown to signed-in personnel." })) return;
  skeleton(el, 10, 3);
  let enc, staff, history, assignees;
  try {
    [enc, staff, assignees] = await Promise.all([api.encounter(id), getStaff(), getAssignees()]);
    history = await api.patient(enc.patient_id).catch(() => ({ encounters: [] }));
  } catch (err) {
    errorState(el, err, () => renderPatient(el, id, { readOnly, onChange, onDeleted }));
    return;
  }
  state.opened.add(Number(id));
  emit("opened", id);
  const staffName = (sid) => staff.find((s) => s.id === sid)?.name || "Unassigned";
  const earlier = history.encounters.filter((e) => e.encounter_id < enc.encounter_id).reverse();
  const a = enc.admission;
  const perms = enc.permissions || {};
  const scored = enc.score_status !== "incomplete-data" && enc.probability != null;

  el.innerHTML = `
    <div class="pt-head">
      <div class="pt-head__id">
        <h2>Encounter ${enc.encounter_id}</h2>
        <div class="pt-head__meta">Patient ${esc(enc.patient_id)} · Age ${ageLabel(enc.age_band)} · ${sexLabel(enc.sex)} ·
          Discharged ${dateMed(enc.discharge_date)} <span class="muted">(${enc.source === "registered" ? "actual date" : "simulated date"})</span></div>
      </div>
      ${scored ? `<div class="pt-risk">
        <div class="pt-risk__num">${pct(enc.probability)}</div>
        <div class="pt-risk__label">Estimated 30-day readmission risk</div>
        ${tierBadge(enc.tier)}
      </div>` : `<div class="pt-risk"><div class="pt-risk__label">No risk score yet</div>
        <span class="badge badge--warn">Incomplete data</span></div>`}
    </div>

    ${enc.deleted ? `<div class="deleted-banner" role="status"><b>Deleted record.</b>
      ${enc.deleted.via === "patient" ? "Removed with the whole patient profile" : "This encounter was removed"}
      by ${esc(enc.deleted.by || "unknown")} on ${dateTime(enc.deleted.at)}${enc.deleted.reason ? ` · “${esc(enc.deleted.reason)}”` : ""}.
      It is hidden from worklists and analytics; nothing was erased.
      ${perms.can_restore ? '<a href="#/coordinator/admin-deleted">Review deleted records</a>' : ""}</div>` : ""}

    <div data-phone></div>

    ${readOnly && enc.outcome_known ? `<div class="outcome-known"><b>${enc.readmitted_30d ? "Readmitted within 30 days" : "No readmission within 30 days"}.</b>
      ${enc.readmitted_30d && enc.tier === "Low" ? " Scored Low at discharge, so this case was missed by the worklist." : ""}</div>` : ""}
    ${readOnly && !enc.outcome_known && enc.source === "registered" ? `<p class="muted small">30-day readmission outcome not known yet.</p>` : ""}

    <section class="why" aria-labelledby="why-h">
      <h3 id="why-h">Why this patient</h3>
      ${enc.reasons.length ? `<ol>${enc.reasons.map((r) => `<li>${esc(r)}</li>`).join("")}</ol>` : '<p class="muted small">Not available until the record has a risk score.</p>'}
      <p class="caption">The patient's strongest recorded risk factors. They explain the score in plain terms; they are not the model's internal weights.</p>
    </section>

    <section class="pt-section"><h3>This admission</h3>
      <dl class="facts">
        <div><dt>Length of stay</dt><dd>${a.length_of_stay} day${a.length_of_stay === 1 ? "" : "s"}</dd></div>
        <div><dt>Admission type</dt><dd>${esc(a.admission_type)}</dd></div>
        <div><dt>Admitted from</dt><dd>${esc(a.admission_source)}</dd></div>
        <div><dt>Discharged to</dt><dd>${esc(a.discharge_destination)}</dd></div>
        <div><dt>Lab procedures</dt><dd>${a.lab_procedures}</dd></div>
        <div><dt>Medications given</dt><dd>${a.medications_count}</dd></div>
      </dl>
    </section>

    <section class="pt-section"><h3>Diagnoses</h3>
      <table class="mini-table"><thead><tr><th></th><th>ICD-9</th><th>Group</th></tr></thead><tbody>
        ${enc.diagnoses.map((d) => `<tr><td>${POS[d.position - 1]}</td><td class="tabular">${esc(d.code || "Not recorded")}</td><td>${esc(d.group)}</td></tr>`).join("")}
      </tbody></table>
      <p class="caption">${a.diagnoses_count} diagnoses recorded in total; the first three are shown.</p>
    </section>

    <div class="grid-2" style="gap:24px">
      <section class="pt-section"><h3>Diabetes medications</h3>
        ${enc.medications.length ? `<table class="mini-table"><tbody>${enc.medications.map((m) => `<tr><td>${esc(m.name)}</td><td class="num">${
          m.status === "Up" ? '<span class="change change--up">Dose increased</span>' : m.status === "Down" ? '<span class="change change--down">Dose decreased</span>' : "No change"}</td></tr>`).join("")}</tbody></table>`
          : '<p class="muted small">No diabetes medications prescribed at discharge.</p>'}
      </section>
      <section class="pt-section"><h3>Labs</h3>
        <dl class="facts" style="grid-template-columns:1fr">
          <div><dt>A1C</dt><dd>${enc.labs.a1c ? A1C[enc.labs.a1c] || enc.labs.a1c : "Not measured"}</dd></div>
          <div><dt>Max glucose</dt><dd>${enc.labs.max_glucose ? GLU[enc.labs.max_glucose] || enc.labs.max_glucose : "Not measured"}</dd></div>
        </dl>
      </section>
    </div>

    <section class="pt-section"><h3>Visits in the year before admission</h3>
      <dl class="facts" style="grid-template-columns:repeat(3,1fr)">
        <div><dt>Inpatient</dt><dd>${enc.prior_visits.inpatient}</dd></div>
        <div><dt>Emergency</dt><dd>${enc.prior_visits.emergency}</dd></div>
        <div><dt>Outpatient</dt><dd>${enc.prior_visits.outpatient}</dd></div>
      </dl>
    </section>

    <section class="pt-section"><h3>Earlier encounters in our records</h3>
      ${earlier.length ? `<ol class="timeline">${earlier.map((e) => `<li>
          <div class="when">Encounter ${e.encounter_id}</div>
          <div>${e.length_of_stay}-day stay · ${esc(e.diag_group)} · discharged to ${esc(e.discharge_destination.toLowerCase())}</div>
          <div class="small muted">${esc(e.readmitted)}</div></li>`).join("")}</ol>
          <p class="caption">Most recent first. The historical data has visit order but no visit dates.</p>`
        : '<p class="muted small">No earlier encounters for this patient in the dataset.</p>'}
    </section>

    <div data-fu></div>
    <div data-danger></div>`;

  const box = el.querySelector("[data-fu]");
  // Contact details (name, phone) are clinical-only; analysts get the de-identified record.
  if (CLINICAL_ROLES.includes(state.account?.role)) renderPhone(el.querySelector("[data-phone]"), enc.patient_id);
  if (readOnly || !perms.can_create_followup && !enc.followup) renderReadOnlyFollowup(box, enc, staffName);
  else renderFollowupBox(box, enc, staff, staffName, onChange, assignees);
  renderDangerZone(el.querySelector("[data-danger]"), enc, history, { onDeleted, reload: () => renderPatient(el, id, { readOnly, onChange, onDeleted }) });
  icons();
}

/* Delete one encounter vs the whole patient profile (soft delete; see backend/records.py). */
function renderDangerZone(el, enc, history, { onDeleted, reload }) {
  const p = enc.permissions || {};
  if (!el || !(p.can_delete_encounter || p.can_delete_patient || p.can_restore)) return;
  const others = history.encounters.filter((e) => e.encounter_id !== enc.encounter_id && !e.deleted).length;
  const openFu = enc.followup && enc.followup.status !== "done";
  el.innerHTML = `
    <section class="pt-section danger-zone" aria-labelledby="dz-h">
      <h3 id="dz-h">Manage record</h3>
      <div class="danger-zone__row">
        ${p.can_delete_encounter ? `<div><button class="btn btn--sm btn--danger-quiet" type="button" data-del-enc><i data-lucide="trash-2"></i>Delete this encounter</button>
          <p class="small muted">Removes only hospital stay ${esc(enc.encounter_id)}.${others ? ` The patient's ${others} other encounter${others > 1 ? "s stay" : " stays"}.` : ""}</p></div>` : ""}
        ${p.can_delete_patient ? `<div><button class="btn btn--sm btn--danger-quiet" type="button" data-del-pat><i data-lucide="user-x"></i>Delete patient profile</button>
          <p class="small muted">Removes patient ${esc(enc.patient_id)} and all ${others + 1} of their encounters.</p></div>` : ""}
        ${p.can_restore ? `<div><button class="btn btn--sm" type="button" data-restore><i data-lucide="archive-restore"></i>Restore</button>
          <p class="small muted">Administrators can bring back deleted records.</p></div>` : ""}
      </div>
    </section>`;
  icons();
  const done = (msg) => { toast(msg); dataChanged("records"); onDeleted?.(); };
  el.querySelector("[data-del-enc]")?.addEventListener("click", async () => {
    const r = await confirmWithReason({
      title: `Delete encounter ${enc.encounter_id}?`,
      body: "This removes one hospital stay from worklists, follow-up lists and live analytics.",
      points: [
        others ? `The patient profile and their ${others} other encounter${others > 1 ? "s" : ""} are not affected.` : "The patient profile stays; it just has no other encounters.",
        "The risk score, follow-ups and history are kept for audit; nothing is erased.",
        ...(openFu ? ["Its open follow-up disappears from the assignee's list."] : []),
        "An administrator can restore it.",
      ],
      confirmLabel: "Delete encounter",
    });
    if (!r.ok) return;
    try { await api.deleteEncounter(enc.encounter_id, r.reason); done(`Encounter ${enc.encounter_id} deleted.`); }
    catch (ex) { toast(ex.message); }
  });
  el.querySelector("[data-del-pat]")?.addEventListener("click", async () => {
    const r = await confirmWithReason({
      title: `Delete patient ${enc.patient_id} and all their encounters?`,
      body: "This removes the whole patient profile, not just this hospital stay.",
      points: [
        `${others + 1} encounter${others ? "s" : ""} will be hidden from worklists, follow-up lists and live analytics.`,
        "Medical history, risk scores, follow-ups and the audit trail are kept, not erased.",
        "An administrator can restore the profile with its encounters.",
      ],
      confirmLabel: "Delete patient profile",
    });
    if (!r.ok) return;
    try { await api.deletePatient(enc.patient_id, r.reason); done(`Patient ${enc.patient_id} deleted.`); }
    catch (ex) { toast(ex.message); }
  });
  el.querySelector("[data-restore]")?.addEventListener("click", async () => {
    try {
      if (enc.deleted?.via === "patient") await api.restorePatient(enc.patient_id);
      else await api.restoreEncounter(enc.encounter_id);
      toast("Record restored."); dataChanged("records"); reload();
    } catch (ex) { toast(ex.message); }
  });
}

function renderReadOnlyFollowup(box, enc, staffName) {
  if (!enc.followup) return;
  const fu = enc.followup;
  box.innerHTML = `<section class="fu-box"><div class="fu-box__head"><h3>Follow-up</h3>${statusBadge(fu)}</div>
    <div class="fu-box__body"><p>${esc(fu.action_type)} · ${esc(staffName(fu.assigned_to))}</p>
    ${fu.restricted ? restrictedNote(fu, staffName) : eventsList(fu, staffName)}</div></section>`;
}

function restrictedNote(fu, staffName) {
  return `<p class="small muted">This follow-up is assigned to ${esc(staffName(fu.assigned_to))}. Notes and contact history are visible only to them, the coordinator who assigned it and administrators.</p>`;
}

function statusBadge(fu) {
  const label = fu?.restricted ? (fu.status_label || (fu.status === "done" ? "Closed" : "Assigned")) : followupStatusLabel(fu);
  const cls = fu?.status === "done" ? "badge--done" : fu ? "badge--info" : "badge--muted";
  return `<span class="badge ${cls}">${esc(label)}</span>`;
}

function eventsList(fu, staffName) {
  return `<ol class="events" aria-label="Follow-up history">${fu.events.map((e) => `
    <li><time datetime="${e.at}">${dateTime(e.at)}</time>
      <div><b>${esc(e.event_type)}</b>${e.note ? ` · ${esc(e.note)}` : ""}<div class="small muted">${esc(staffName(e.staff_id))}</div></div></li>`).join("")}</ol>`;
}

const personLabel = (p) => `${esc(p.name)}${p.role ? ` · ${esc(p.role)}` : ""}${p.self ? " (you)" : ""}`;

function renderFollowupBox(box, enc, staff, staffName, onChange, assignees = []) {
  const fu = enc.followup;
  const suggestion = SUGGESTED_ACTIONS[enc.tier];
  const rerender = () => renderFollowupBox(box, enc, staff, staffName, onChange, assignees);
  const staffLabel = (sid) => {
    const s = staff.find((x) => x.id === sid);
    return s ? personLabel({ ...s, self: sid === state.staffId }) : "Unassigned";
  };

  const perms = enc.permissions || {};
  const isCoordinator = state.account?.role === "Care Coordinator";
  if (!fu) {
    // The API returns only the people this account may assign to (see /api/followups/assignees).
    const others = assignees.filter((p) => !p.self), me = assignees.filter((p) => p.self);
    if (!assignees.length && !perms.can_assign_others) {
      box.innerHTML = `<section class="fu-box"><div class="fu-box__head"><h3>Follow-up</h3>${statusBadge(null)}</div>
        <div class="fu-box__body"><p class="small muted">Your account has no Personnel ID, so you can't take on follow-ups. Ask an administrator to link one.</p></div></section>`;
      return;
    }
    let options, hint;
    if (isCoordinator) {          // delegate to a nurse (explicit choice), or take it yourself
      options = `<option value="">Choose a nurse…</option>`
        + (others.length ? `<optgroup label="Nurses">${others.map((p) => `<option value="${esc(p.id)}">${personLabel(p)}</option>`).join("")}</optgroup>` : "")
        + (me.length ? `<optgroup label="Yourself">${me.map((p) => `<option value="${esc(p.id)}">${personLabel(p)}</option>`).join("")}</optgroup>` : "");
      hint = others.length ? "Choose the nurse who will carry out this intervention and record its outcome. Only nurses with an active, verified account are listed."
        : "No nurse has an active, verified account right now, so you can only assign this to yourself. Ask an administrator to activate nurse accounts.";
    } else if (perms.can_assign_others) {     // administrator: anyone on the staff list, as before
      options = (!state.staffId ? '<option value="">Unassigned</option>' : "")
        + assignees.map((p) => `<option value="${esc(p.id)}"${p.self ? " selected" : ""}>${personLabel(p)}</option>`).join("");
      hint = "";
    } else {                                   // nurse: always themselves
      options = me.map((p) => `<option value="${esc(p.id)}" selected>${personLabel(p)}</option>`).join("");
      hint = "Follow-ups you create are assigned to you. A care coordinator or administrator can assign them to other people.";
    }
    box.innerHTML = `
      <section class="fu-box" aria-labelledby="fu-h">
        <div class="fu-box__head"><h3 id="fu-h">Follow-up</h3>${statusBadge(null)}</div>
        <form class="fu-box__body" novalidate>
          <p class="fu-suggest">Suggested for ${enc.tier.toLowerCase()} risk: <b>${esc(suggestion)}</b></p>
          <div class="fu-row">
            <div class="field"><label for="fu-action">Action type</label>
              <select id="fu-action" class="select">${ACTION_TYPES.map((t) => `<option${t === suggestion ? " selected" : ""}>${esc(t)}</option>`).join("")}</select></div>
            <div class="field"><label for="fu-staff">Assign to</label>
              <select id="fu-staff" class="select" aria-describedby="fu-staff-err"${perms.can_assign_others ? "" : " disabled"}>${options}</select>
              ${hint ? `<span class="small muted">${esc(hint)}</span>` : ""}
              <span class="field-error" id="fu-staff-err" aria-live="polite"></span></div>
          </div>
          <div class="field" data-reason hidden>
            <label for="fu-reason">Reason for change (required)</label>
            <textarea id="fu-reason" class="textarea" aria-describedby="fu-reason-err" placeholder="For example: patient already has a clinic appointment on Monday"></textarea>
            <span class="field-error" id="fu-reason-err" aria-live="polite"></span>
          </div>
          <div><button class="btn btn--primary" type="submit">Create follow-up</button></div>
        </form>
      </section>`;
    const form = box.querySelector("form");
    const action = form.querySelector("#fu-action");
    const who = form.querySelector("#fu-staff");
    const whoErr = form.querySelector("#fu-staff-err");
    const reasonWrap = form.querySelector("[data-reason]");
    const reason = form.querySelector("#fu-reason");
    const err = form.querySelector("#fu-reason-err");
    action.addEventListener("change", () => { reasonWrap.hidden = action.value === suggestion; err.textContent = ""; });
    who.addEventListener("change", () => { whoErr.textContent = ""; });
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (isCoordinator && !who.value) {
        whoErr.textContent = "Choose who will carry out this follow-up.";
        who.focus();
        return;
      }
      const changed = action.value !== suggestion;
      if (changed && reason.value.trim().length < 3) {
        err.textContent = "Give a short reason for choosing a different action.";
        reason.focus();
        return;
      }
      const btn = form.querySelector("[type=submit]");
      btn.disabled = true;
      try {
        enc.followup = await api.createFollowup({
          prediction_id: enc.prediction_id, action_type: action.value,
          assigned_to: who.value || undefined, override_reason: changed ? reason.value.trim() : undefined,
        });
        const to = assignees.find((p) => p.id === enc.followup.assigned_to);
        toast(to && !to.self ? `Follow-up for encounter ${enc.encounter_id} assigned to ${to.name}.` : `Follow-up created for encounter ${enc.encounter_id}.`);
        // Refresh permissions (reassign / log outcome) for the new follow-up from the API.
        enc.permissions = (await api.encounter(enc.encounter_id).catch(() => null))?.permissions || enc.permissions;
        onChange?.(enc.followup);
        emit("followups");
        rerender();
        box.querySelector("h3")?.focus?.();
      } catch (ex) {
        btn.disabled = false;
        if (ex.status === 403 || /assign|nurse|staff/i.test(ex.message)) whoErr.textContent = ex.message;
        else { err.textContent = ex.message; reasonWrap.hidden = false; }
      }
    });
    return;
  }

  if (fu.restricted) { renderReadOnlyFollowup(box, enc, staffName); return; }
  const open = fu.status !== "done";
  const canLog = open && perms.can_log_followup;
  const reassignTo = assignees.filter((p) => p.id !== fu.assigned_to);
  const canReassign = open && perms.can_reassign && reassignTo.length > 0;
  box.innerHTML = `
    <section class="fu-box" aria-labelledby="fu-h">
      <div class="fu-box__head"><h3 id="fu-h" tabindex="-1">Follow-up</h3>${statusBadge(fu)}</div>
      <div class="fu-box__body">
        <dl class="facts" style="grid-template-columns:1fr">
          <div><dt>Action</dt><dd>${esc(fu.action_type)}</dd></div>
          <div><dt>Assigned to</dt><dd>${staffLabel(fu.assigned_to)}</dd></div>
          <div><dt>Status</dt><dd>${esc(followupStatusLabel(fu))}${open ? "" : " · no further outcomes can be logged"}</dd></div>
          <div><dt>Due</dt><dd>${dateTime(fu.due_at)}</dd></div>
          ${fu.override_reason ? `<div><dt>Reason for change</dt><dd>${esc(fu.override_reason)}</dd></div>` : ""}
        </dl>
        ${open && !perms.can_log_followup ? `<p class="small muted">${perms.can_reassign
          ? `${esc(staffName(fu.assigned_to))} carries out this follow-up and records its outcomes. Their contact attempts, notes and status appear in the history below.`
          : `Only ${esc(staffName(fu.assigned_to))} can log outcomes for this follow-up.`}</p>` : ""}
        ${canReassign ? `
        <div class="fu-row" data-reassign>
          <div class="field"><label for="fu-reassign">Reassign to</label>
            <select id="fu-reassign" class="select" aria-describedby="fu-reassign-err"><option value="">Choose a nurse…</option>${reassignTo.map((p) => `<option value="${esc(p.id)}">${personLabel(p)}</option>`).join("")}</select>
            <span class="field-error" id="fu-reassign-err" aria-live="polite"></span></div>
          <div class="field" style="align-self:end"><button class="btn btn--sm" type="button" data-reassign-btn>Reassign</button></div>
        </div>` : ""}
        ${canLog ? `
        <div class="field"><label for="ev-note">Log an outcome <span class="muted">(note optional)</span></label>
          <textarea id="ev-note" class="textarea" rows="2" placeholder="For example: spoke to daughter, booked GP review for Tuesday"></textarea></div>
        <div class="outcomes" role="group" aria-label="Outcome">${OUTCOME_EVENTS.map((t) => `<button class="btn btn--sm" type="button" data-ev="${esc(t)}">${esc(t)}</button>`).join("")}</div>
        <p class="caption">Logging records what you did; the app does not contact the patient for you. “Closed” completes the follow-up.</p>` : ""}
        <div><div class="field-label" style="margin-bottom:4px">History</div>${eventsList(fu, staffName)}</div>
      </div>
    </section>`;
  box.querySelector("[data-reassign-btn]")?.addEventListener("click", async (e) => {
    const sel = box.querySelector("#fu-reassign"), rErr = box.querySelector("#fu-reassign-err");
    if (!sel.value) { rErr.textContent = "Choose who should carry out this follow-up."; sel.focus(); return; }
    e.target.disabled = true;
    try {
      enc.followup = await api.updateFollowup(fu.id, { assigned_to: sel.value });
      toast(`Follow-up reassigned to ${staffName(enc.followup.assigned_to)}.`);
      enc.permissions = (await api.encounter(enc.encounter_id).catch(() => null))?.permissions || enc.permissions;
      onChange?.(enc.followup);
      emit("followups");
      rerender();
      box.querySelector("h3")?.focus();
    } catch (ex) { rErr.textContent = ex.message; e.target.disabled = false; }
  });
  box.querySelectorAll("[data-ev]").forEach((b) => b.addEventListener("click", async () => {
    const type = b.dataset.ev;
    box.querySelectorAll("[data-ev]").forEach((x) => { x.disabled = true; });
    try {
      let next = await api.addEvent(fu.id, { event_type: type, note: box.querySelector("#ev-note").value.trim() });
      const status = type === "Closed" ? "done" : "in_progress";
      if (next.status !== status) next = await api.updateFollowup(fu.id, { status });
      enc.followup = next;
      if (next.status === "done") enc.permissions = { ...perms, can_log_followup: false, can_reassign: perms.can_reassign && state.isAdmin };
      toast(`Logged "${type}" for encounter ${enc.encounter_id}.`);
      onChange?.(next);
      emit("followups");
      rerender();
      box.querySelector("h3")?.focus();
    } catch (ex) {
      toast(ex.message);
      box.querySelectorAll("[data-ev]").forEach((x) => { x.disabled = false; });
    }
  }));
}

/* Phone contact block: masked by default, unmask for authorized roles.
   Unauthenticated requests return 401 — handled gracefully (no redirect). */
function renderPhone(el, patientId) {
  if (!el) return;
  el.innerHTML = `<p class="muted small">Loading contact…</p>`;
  api.patientContact(patientId).then((c) => {
    const canEdit = ["Administrator", "Nurse", "Care Coordinator"].includes(state.account?.role);
    el.innerHTML = `
      <section class="pt-section" style="border-top:1px solid rgba(11,60,93,.15);padding-top:12px" aria-labelledby="ph-h">
        <h3 id="ph-h">Contact</h3>
        <dl class="facts" style="grid-template-columns:1fr 1fr 1fr">
          <div><dt>Primary phone</dt><dd class="tabular" data-ph-primary>${esc(c.phone_number || "Not registered")}</dd></div>
          <div><dt>Alternate phone</dt><dd class="tabular" data-ph-alt>${esc(c.alternate_phone_number || "—")}</dd></div>
          <div><dt>Name</dt><dd>${esc(c.full_name || "—")}</dd></div>
        </dl>
        <div style="display:flex;gap:8px;margin-top:8px;flex-wrap:wrap">
          ${c.can_unmask && c.masked ? `<button class="btn btn--sm" type="button" data-unmask>Show full number</button>` : ""}
          ${c.masked === false ? '<span class="muted small">Full number shown (access is audited)</span>' : ""}
          ${!c.masked && canEdit ? `<button class="btn btn--sm" type="button" data-edit>Edit</button>` : ""}
        </div>
      </section>`;
    el.querySelector("[data-unmask]")?.addEventListener("click", async () => {
      try {
        const full = await api.patientContact(patientId, true);
        el.querySelector("[data-ph-primary]").textContent = full.phone_number || "Not registered";
        el.querySelector("[data-ph-alt]").textContent = full.alternate_phone_number || "—";
        el.querySelector("[data-unmask]")?.remove();
        el.insertAdjacentHTML("beforeend", '<span class="muted small">Full number shown (access is audited)</span>');
      } catch (ex) { /* masked fallback */ }
    });
    el.querySelector("[data-edit]")?.addEventListener("click", () => {
      const newPhone = prompt("New primary phone (leave blank to keep):");
      if (!newPhone) return;
      api.updateContact(patientId, { phone_number: newPhone }).then(() => renderPhone(el, patientId));
    });
  }).catch((err) => {
    if (err?.status === 401) {
      // Session expired: the router re-renders with the sign-in form; show a hint meanwhile.
      el.innerHTML = `
        <section class="pt-section" style="border-top:1px solid rgba(11,60,93,.15);padding-top:12px">
          <h3>Contact</h3>
          <p class="muted small">Sign in as clinical staff to view contact details.</p>
          <button class="btn btn--sm" type="button" data-phone-signin>Staff Sign In</button>
        </section>`;
      el.querySelector("[data-phone-signin]")?.addEventListener("click", () => {
        import("../../components/header.js").then((m) => {
          m.openSignInModal(el, () => renderPhone(el, patientId));
        });
      });
    } else {
      el.innerHTML = '<p class="muted small">No registered contact for this patient.</p>';
    }
  });
}

/* Full-page route: #/coordinator/patient/:id */
export async function render(main, { param, role }) {
  const back = role === "analyst" ? "#/analyst/missed" : "#/coordinator/worklist";
  main.innerHTML = `
    <p style="margin-bottom:16px"><a href="${back}"><i data-lucide="arrow-left"></i> Back to ${role === "analyst" ? "missed readmissions" : "today's worklist"}</a></p>
    <div class="panel panel--pad" style="max-width:860px" data-body></div>`;
  await renderPatient(main.querySelector("[data-body]"), param, {
    readOnly: role === "analyst",
    onDeleted: () => { location.hash = back; },
  });
}

