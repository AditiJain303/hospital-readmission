import { api } from "../../api.js";
import { state, setCapacity, on, todayIso, loadCalendar, dataChanged, CLINICAL_ROLES } from "../../state.js";
import { DIAG_GROUPS, SUGGESTED_ACTIONS } from "../../config.js";
import { requireSignIn } from "../../components/signIn.js";
import { esc, num, ageLabel, sexLabel, dateLong } from "../../format.js";
import { tierBadge, riskCell } from "../../components/tierBadge.js";
import { statStrip } from "../../components/statBlock.js";
import { skeleton, errorState, emptyState, toast, icons } from "../../components/states.js";
import { confirmDialog, confirmWithChoice } from "../../components/dialog.js";
import { openDrawer, closeDrawer } from "../../components/drawer.js";
import { makeTable, numCol, htmlCol, keyboardRows } from "../../table.js";
import { renderPatient } from "./patient.js";

const statusCell = (s) => {
  const cls = s === "Not started" ? "" : s === "Closed" ? " status--done" : " status--active";
  return `<span class="status${cls}">${esc(s)}</span>`;
};

export async function render(main) {
  const f = { tier: "", diag_group: "" };
  let table = null, data = null, openId = null, timer = null;

  main.innerHTML = `
    <header class="page-head">
      <div class="page-head__text">
        <h1>General worklist</h1>
        <p>Every eligible discharge for the chosen day, ranked by estimated 30-day readmission risk. Work down from the top until you reach capacity, then review, assign and log outcomes.</p>
      </div>
    </header>
    <div data-gate></div>`;
  // Guests and analysts get a read-only, de-identified worklist (the API strips the rest too).
  const readOnly = !CLINICAL_ROLES.includes(state.account?.role);
  const cal = await loadCalendar(api);
  const today = todayIso();
  main.querySelector("[data-gate]").outerHTML = `
    ${readOnly ? `<p class="band" data-readonly><b>Read-only view.</b> De-identified risk predictions only. ${state.account
      ? "Your role can't assign follow-ups or open patient records here."
      : "Personnel sign in to see patient details, assign follow-ups and log outcomes."}</p>`
      : `<ol class="steps" data-steps aria-label="Today's steps"></ol>`}

    <div class="band controls" role="group" aria-label="Worklist settings">
      <div class="field"><label for="wl-date">Discharge date</label><input id="wl-date" class="input" style="width:170px">
        <span class="small muted" data-date-kind></span></div>
      <div class="field"><label for="wl-cap">Patients we can follow up today</label>
        <div class="capacity"><input id="wl-cap" class="input input--num" type="number" min="1" max="300" inputmode="numeric">
          <div class="slider" data-slider aria-label="Capacity slider"></div></div></div>
      <div class="field"><label for="wl-tier">Risk tier</label>
        <select id="wl-tier" class="select" style="width:150px"><option value="">All tiers</option><option>High</option><option>Medium</option><option>Low</option></select></div>
      <div class="field"><label for="wl-diag">Primary diagnosis group</label>
        <select id="wl-diag" class="select" style="width:200px"><option value="">All groups</option>${DIAG_GROUPS.map((g) => `<option>${g}</option>`).join("")}</select></div>
    </div>

    <div class="section" data-stats style="margin-top:24px"></div>

    <div class="section table-wrap">
      <div class="table-toolbar">
        <span data-count class="muted small"></span><span class="spacer"></span>
        ${readOnly ? "" : `<button class="btn btn--primary" type="button" data-bulk>Assign suggested actions to all above the line</button>`}
      </div>
      <div data-table-state></div>
      <div data-table></div>
    </div>`;

  const $ = (s) => main.querySelector(s);
  const capInput = $("#wl-cap");
  capInput.value = state.capacity;

  // Date picker
  const fp = window.flatpickr($("#wl-date"), {
    defaultDate: state.worklistDate || cal?.latest_discharge_date || today, dateFormat: "Y-m-d", altInput: true,
    altFormat: "j M Y", maxDate: today, minDate: cal?.first_date,
    onChange: ([d], iso) => { if (iso) { state.worklistDate = iso; load(true); } },
  });
  fp.altInput.setAttribute("aria-label", "Discharge date");
  fp.altInput.classList.add("input");
  fp.altInput.style.width = "170px";

  // Capacity slider + input stay in sync
  const slider = $("[data-slider]");
  window.noUiSlider.create(slider, { start: state.capacity, step: 1, connect: [true, false], range: { min: 1, max: 150 } });
  slider.querySelector(".noUi-handle").setAttribute("aria-label", "Patients we can follow up today");
  const applyCapacity = (n, from) => {
    n = Math.max(1, Math.min(300, Math.round(Number(n) || 1)));
    if (from !== "input") capInput.value = n;
    if (from !== "slider") slider.noUiSlider.set(n);
    setCapacity(n);
    drawCutoff();
    clearTimeout(timer);
    timer = setTimeout(() => load(false), 180);
  };
  slider.noUiSlider.on("slide", ([v]) => applyCapacity(v, "slider"));
  capInput.addEventListener("change", () => applyCapacity(capInput.value, "input"));

  $("#wl-tier").addEventListener("change", (e) => { f.tier = e.target.value; load(false); });
  $("#wl-diag").addEventListener("change", (e) => { f.diag_group = e.target.value; load(false); });
  $("[data-bulk]")?.addEventListener("click", bulkAssign);

  function cutoffRank() {
    const within = (data?.rows || []).filter((r) => r.rank <= state.capacity);
    return within.length ? within[within.length - 1].rank : null;
  }
  function formatRow(row) {
    const d = row.getData();
    const el = row.getElement();
    const cut = cutoffRank();
    el.classList.toggle("is-below", d.rank > state.capacity);
    el.classList.toggle("is-cutoff", d.rank === cut);
    el.classList.toggle("is-open", d.encounter_id === openId);
    if (d.rank === cut) el.dataset.cutoff = `Capacity: ${state.capacity}`; else delete el.dataset.cutoff;
  }
  function drawCutoff() { table?.getRows().forEach(formatRow); }

  function renderStats() {
    const s = data.summary;
    $("[data-stats]").innerHTML = statStrip([
      { label: "Discharges", value: num(s.discharges), context: dateLong(data.date) },
      { label: "High risk", value: num(s.high), context: s.discharges ? `${Math.round((s.high / s.discharges) * 100)}% of discharges` : "" },
      { label: "Within capacity", value: num(s.within_capacity), context: `Top ${s.within_capacity} by risk get follow-up` },
      { label: "High-risk patients below the cut-off", value: num(s.high_below_cutoff), warn: s.high_below_cutoff > 0,
        context: s.high_below_cutoff > 0 ? "Not covered at this capacity" : "All high-risk patients covered" },
    ]);
    const k = s.within_capacity;
    $("[data-count]").textContent = `${num(data.rows.length)} of ${num(s.discharges)} discharges shown${f.tier || f.diag_group ? " (filtered)" : ""}, ranked by risk`
      + (s.incomplete ? ` · ${num(s.incomplete)} registered without a score (incomplete data)` : "");
    $("[data-date-kind]").textContent = data.date === data.today ? "Today (actual date)"
      : data.simulated ? "Historical dataset (simulated date)" : "Actual discharge date";
    if (readOnly) { icons(); return; }      // no workflow steps or bulk actions for a read-only view
    const reviewed = data.all.filter((r) => r.rank <= k && state.opened.has(r.encounter_id)).length;
    const assigned = s.assigned_within_capacity;
    const logged = data.all.filter((r) => !["Not started", "Assigned"].includes(r.followup_status)).length;
    const steps = [
      { t: "Worklist", v: `${num(s.discharges)} discharges`, done: true },
      { t: "Capacity", v: `${k}`, done: true },
      { t: "Review", v: `${reviewed} of ${k} opened`, done: k > 0 && reviewed >= k },
      { t: "Assign", v: `${assigned} of ${k} assigned`, done: k > 0 && assigned >= k },
      { t: "Outcomes", v: `${logged} logged`, done: false },
    ];
    const current = steps.findIndex((x) => !x.done);
    $("[data-steps]").innerHTML = steps.map((x, i) => `<li class="${x.done ? "is-done" : i === current ? "is-current" : ""}"${i === current ? ' aria-current="step"' : ""}>
      <span class="n">${x.done ? '<i data-lucide="check"></i>' : i + 1}</span><span>${x.t}: <b>${x.v}</b></span></li>`).join("");
    $("[data-bulk]").disabled = !data.all.some((r) => r.rank <= k && !r.followup_id);
    icons();
    main.querySelectorAll(".steps svg.lucide").forEach((s) => { s.style.width = "13px"; s.style.height = "13px"; });
  }

  async function load(showSkeleton) {
    const stateEl = $("[data-table-state]");
    const tableEl = $("[data-table]");
    if (showSkeleton || !table) { tableEl.hidden = true; skeleton(stateEl, 10, 8); }
    try {
      const q = { date: state.worklistDate || undefined, capacity: state.capacity };
      const [res, all] = await Promise.all([
        api.worklist({ ...q, ...f }),
        f.tier || f.diag_group ? api.worklist(q) : null,
      ]);
      data = { ...res, all: (all || res).rows };
      if (!state.worklistDate) {           // server picked the latest discharge day
        state.worklistDate = res.date;
        fp.setDate(res.date, false);
      }
    } catch (err) {
      tableEl.hidden = true;
      $("[data-stats]").innerHTML = "";
      errorState(stateEl, err, () => load(true));
      return;
    }
    renderStats();
    if (!data.summary.discharges) {
      tableEl.hidden = true;
      const latest = cal?.latest_discharge_date;
      emptyState(stateEl, "No scored discharges on this date",
        data.date === today
          ? "Nobody discharged today has been registered and scored yet. Register patients under Add new patient, or pick an earlier date."
          : `Choose another discharge date.${latest ? ` The most recent day with discharges is ${dateLong(latest)}.` : ""}`);
      return;
    }
    stateEl.innerHTML = "";
    tableEl.hidden = false;
    if (!table) await buildTable(tableEl);
    await table.replaceData(data.rows);
    drawCutoff();
  }

  async function buildTable(el) {
    table = await makeTable(el, {
      index: "encounter_id",
      data: [],
      placeholder: "No discharges match these filters.",
      rowFormatter: formatRow,
      columns: [
        numCol("Rank", "rank", null, { width: 88 }),
        htmlCol("Encounter ID", "encounter_id", (v, d) => `<span class="num">${esc(v)}</span>${d.source === "registered" ? ' <span class="badge badge--info" title="Registered in this app">New</span>' : ""}`, { width: 150 }),
        { title: "Age band", field: "age_band", width: 116, formatter: (c) => ageLabel(c.getValue()) },
        { title: "Sex", field: "sex", width: 92, formatter: (c) => sexLabel(c.getValue()) },
        { title: "Diagnosis group", field: "diag_group", width: 168 },
        numCol("Risk", "probability", riskCell, { width: 150, sorter: "number" }),
        htmlCol("Tier", "tier", tierBadge, { width: 120, sorter: (a, b) => ({ High: 3, Medium: 2, Low: 1 }[a] - { High: 3, Medium: 2, Low: 1 }[b]) }),
        { title: "Top reason", field: "top_reason", minWidth: 200, tooltip: true },
        ...(readOnly ? [] : [htmlCol("Follow-up", "followup_status", statusCell, { width: 150 })]),
      ],
    });
    keyboardRows(table, (d) => openPatient(d.encounter_id));
  }

  function openPatient(id) {
    if (readOnly) {           // patient records need a clinical sign-in
      openDrawer({ label: "Sign in to view this patient", render: (body) => requireSignIn(body, state.account, {
        title: "Sign in to view this patient",
        intro: "Patient records are limited to signed-in clinical personnel.",
        allowedRoles: CLINICAL_ROLES,
        deniedText: "Patient records in the worklist are for clinical personnel only.",
      }) });
      return;
    }
    openId = id;
    drawCutoff();
    openDrawer({
      label: `Patient · encounter ${id}`,
      fullPageHref: `#/coordinator/patient/${id}`,
      onClose: () => { openId = null; drawCutoff(); },
      render: (body) => renderPatient(body, id, {
        onChange: () => load(false),
        onDeleted: () => { closeDrawer(); load(false); },
      }).then(() => data && renderStats()),
    });
  }

  // Who the bulk follow-ups go to. Care Coordinators pick a nurse (or themselves) explicitly;
  // administrators may pick anyone (default: themselves, or unassigned); nurses take them themselves.
  async function chooseBulkAssignee(n) {
    const intro = `Each of the ${n} patients above the capacity line without a follow-up gets the suggested action for their tier. Patients who already have a follow-up are skipped. You can change any of them afterwards.`;
    if (!state.canAssignOthers) {
      const ok = await confirmDialog({ title: `Assign suggested actions to ${n} patients?`,
        body: `${intro} They are assigned to you (${state.staffId}).`, confirmLabel: `Assign ${n} follow-ups` });
      return ok ? { ok, value: state.staffId } : { ok: false };
    }
    let people;
    try { people = await api.followupAssignees(); } catch (ex) { toast(ex.message); return { ok: false }; }
    const label = (p) => `${esc(p.name)}${p.role ? ` · ${esc(p.role)}` : ""}${p.self ? " (you)" : ""}`;
    const opt = (p, sel) => `<option value="${esc(p.id)}"${sel ? " selected" : ""}>${label(p)}</option>`;
    const coordinator = state.account?.role === "Care Coordinator";
    const others = people.filter((p) => !p.self), me = people.filter((p) => p.self);
    const optionsHtml = coordinator
      ? `<option value="">Choose a nurse…</option>`
        + (others.length ? `<optgroup label="Nurses">${others.map((p) => opt(p)).join("")}</optgroup>` : "")
        + (me.length ? `<optgroup label="Yourself">${me.map((p) => opt(p)).join("")}</optgroup>` : "")
      : `<option value=""${state.staffId ? "" : " selected"}>Leave unassigned</option>` + people.map((p) => opt(p, p.self)).join("");
    return confirmWithChoice({
      title: `Assign suggested actions to ${n} patients?`, body: intro, label: "Assign all of them to",
      optionsHtml, required: coordinator, requiredText: "Choose who will carry out these follow-ups.",
      hint: coordinator ? "Only nurses with an active, verified account are listed." : "",
      confirmLabel: `Assign ${n} follow-ups`,
    });
  }

  async function bulkAssign() {
    const targets = data.all.filter((r) => r.rank <= state.capacity && !r.followup_id);
    if (!targets.length) return;
    const choice = await chooseBulkAssignee(targets.length);
    if (!choice.ok) return;
    const res = await Promise.allSettled(targets.map((r) => api.createFollowup({
      prediction_id: r.prediction_id, action_type: SUGGESTED_ACTIONS[r.tier], assigned_to: choice.value || undefined,
    })));
    const okN = res.filter((r) => r.status === "fulfilled").length;
    const firstErr = res.find((r) => r.status === "rejected")?.reason?.message;
    toast(okN === targets.length ? `${okN} follow-ups created.` : `${okN} of ${targets.length} follow-ups created. ${firstErr || "Try again for the rest."}`);
    dataChanged("followups");
  }

  const off = on((topic) => {
    if (topic === "opened" && data) renderStats();
    if (topic === "data") load(false);
  });
  await load(true);

  return () => { off(); clearTimeout(timer); fp.destroy(); table?.destroy(); };
}
