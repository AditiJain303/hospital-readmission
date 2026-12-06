import { api } from "../../api.js";
import { state, on, todayIso } from "../../state.js";
import { esc, dateTime, ageLabel, sexLabel, num } from "../../format.js";
import { tierBadge, riskCell } from "../../components/tierBadge.js";
import { skeleton, errorState, emptyState } from "../../components/states.js";
import { statStrip } from "../../components/statBlock.js";
import { openDrawer } from "../../components/drawer.js";
import { requireSignIn } from "../../components/signIn.js";
import { makeTable, numCol, htmlCol, keyboardRows } from "../../table.js";
import { renderPatient } from "./patient.js";

const GROUPS = ["Overdue", "Due today", "In progress", "Upcoming", "Done"];

function nowIso() {
  const t = new Date(), p = (n) => String(n).padStart(2, "0");
  return `${todayIso()}T${p(t.getHours())}:${p(t.getMinutes())}:${p(t.getSeconds())}`;
}

// Grouped against the ACTUAL current time.
function groupOf(f, now, today) {
  if (f.status === "done") return "Done";
  if (f.due_at < now) return "Overdue";
  if (f.status === "in_progress") return "In progress";
  if (f.due_at.slice(0, 10) === today) return "Due today";
  return "Upcoming";
}

export async function render(main) {
  const coordinator = state.account?.role === "Care Coordinator";
  main.innerHTML = `
    <header class="page-head">
      <div class="page-head__text">
        <h1>My follow-ups</h1>
        <p>${coordinator
          ? "Follow-ups assigned to you and the ones you delegated to nurses, grouped by what needs doing next. Open a row to see the patient, the nurse's progress and the contact history."
          : "Follow-ups assigned to you, grouped by what needs doing next. Open a row to log an outcome."}</p>
      </div>
    </header>
    <div data-gate></div>`;
  const gate = main.querySelector("[data-gate]");
  const ok = requireSignIn(gate, state.account, {
    title: "Sign in to see your follow-ups",
    intro: "Your follow-ups are private to you. Sign in with your Personnel ID and password.",
  });
  if (!ok) return;

  const admin = state.isAdmin;
  const mine = state.staffId;
  if (!mine && !admin && !coordinator) {
    emptyState(gate, "No Personnel ID linked to your account",
      "Follow-ups are assigned to a Personnel ID. Ask an administrator to link one to your account.");
    return;
  }

  let table = null, staff = [];
  gate.outerHTML = `
    <div class="band controls">
      ${admin ? `<div class="field"><label for="fu-who">Showing follow-ups for</label>
        <select id="fu-who" class="select" style="width:300px"></select>
        <span class="small muted">Administrators can view anyone's list.</span></div>` :
        `<div class="field"><span class="field-label">Signed in as</span>
          <strong>${esc(state.account.full_name)}${mine ? ` · ${esc(mine)}` : ""}</strong></div>`}
      ${coordinator ? `<div class="field"><label for="fu-scope">Show</label>
        <select id="fu-scope" class="select" style="width:240px">
          <option value="">All my follow-ups</option>
          ${mine ? '<option value="mine">Assigned to me</option>' : ""}
          <option value="delegated">Delegated to nurses</option></select></div>
      <div class="field"><label for="fu-nurse">Assigned nurse</label>
        <select id="fu-nurse" class="select" style="width:260px"><option value="">Any nurse</option></select></div>` : ""}
      <div class="field"><label for="fu-sort">Sort by due time</label>
        <select id="fu-sort" class="select" style="width:180px"><option value="asc">Earliest first</option><option value="desc">Latest first</option></select></div>
    </div>
    <div class="section" data-stats></div>
    <div class="section table-wrap"><div data-state></div><div data-table></div></div>`;
  const $ = (s) => main.querySelector(s);
  const who = $("#fu-who");
  const scopeSel = $("#fu-scope"), nurseSel = $("#fu-nurse");

  async function load() {
    const stateEl = $("[data-state]"), tableEl = $("[data-table]");
    if (!stateEl) return;
    if (!table) skeleton(stateEl, 6, 6);
    let rows;
    try {
      if (!staff.length) staff = await api.staff();
      if (who && !who.options.length) {
        who.innerHTML = (mine ? `<option value="${esc(mine)}">Me (${esc(mine)})</option>` : "") +
          `<option value="">Everyone</option>` +
          staff.filter((s) => s.role && s.id !== mine).map((s) => `<option value="${esc(s.id)}">${esc(s.name)} · ${esc(s.role)}</option>`).join("");
      }
      if (nurseSel && nurseSel.options.length === 1) {
        // Nurses this coordinator can delegate to (active accounts), from the API.
        const nurses = (await api.followupAssignees()).filter((p) => !p.self);
        nurseSel.insertAdjacentHTML("beforeend", nurses.map((p) => `<option value="${esc(p.id)}">${esc(p.name)}${p.role ? ` · ${esc(p.role)}` : ""}</option>`).join(""));
      }
      // The API limits every list to what this account may see; these only narrow it.
      rows = await api.followups(who ? { assigned_to: who.value || undefined }
        : coordinator ? { scope: scopeSel.value || undefined, assigned_to: nurseSel.value || undefined } : {});
    } catch (err) { tableEl.hidden = true; errorState(stateEl, err, load); return; }
    const now = nowIso(), today = todayIso();
    rows = rows.map((r) => ({ ...r, group: groupOf(r, now, today),
      assigned_name: r.assigned_to && r.assigned_to === mine ? "Me"
        : staff.find((s) => s.id === r.assigned_to)?.name || "Unassigned" }));
    const count = (g) => rows.filter((r) => r.group === g).length;
    $("[data-stats]").innerHTML = statStrip([
      { label: "Open", value: num(rows.filter((r) => r.status !== "done").length), context: "Assigned or in progress" },
      { label: "Overdue", value: num(count("Overdue")), warn: count("Overdue") > 0, context: count("Overdue") ? "Past their due time" : "Nothing overdue" },
      { label: "Due today", value: num(count("Due today")), context: today },
      { label: "Completed", value: num(count("Done")), context: "Closed follow-ups" },
    ]);
    if (!rows.length) {
      tableEl.hidden = true;
      if (coordinator) emptyState(stateEl, "No follow-ups to show", "Follow-ups you create on the General worklist, for yourself or a nurse, appear here so you can track them.");
      else emptyState(stateEl, "No follow-ups assigned", "When a coordinator assigns you a follow-up from the General worklist, it appears here.");
      return;
    }
    stateEl.innerHTML = ""; tableEl.hidden = false;
    if (!table) {
      table = await makeTable(tableEl, {
        index: "id", data: rows,
        groupBy: "group", groupValues: [GROUPS], groupStartOpen: (v) => v !== "Done",
        groupHeader: (v, n) => `${v}<span>${n}</span>`,
        initialSort: [{ column: "due_at", dir: $("#fu-sort").value }],
        columns: [
          { title: "Due", field: "due_at", width: 150, formatter: (c) => dateTime(c.getValue()), cssClass: "num" },
          { title: "Encounter ID", field: "encounter_id", width: 130, cssClass: "num" },
          { title: "Patient", field: "patient", headerSort: false, width: 150, formatter: (c) => { const p = c.getValue(); return `${ageLabel(p.age_band)} · ${sexLabel(p.sex)}`; } },
          htmlCol("Tier", "patient", (p) => tierBadge(p.tier), { width: 120, headerSort: false }),
          numCol("Risk", "patient", (p) => (p.probability == null ? "–" : riskCell(p.probability)), { width: 150, headerSort: false }),
          { title: "Action", field: "action_type", minWidth: 220, tooltip: true },
          { title: "Assigned to", field: "assigned_name", width: 140 },
          { title: "Last update", field: "last_event", width: 160 },
        ],
      });
      keyboardRows(table, (d) => openDrawer({
        label: `Patient · encounter ${d.encounter_id}`, fullPageHref: `#/coordinator/patient/${d.encounter_id}`,
        render: (body) => renderPatient(body, d.encounter_id),   // its changes emit "followups" -> load()
      }));
    } else {
      await table.replaceData(rows);
      table.setSort("due_at", $("#fu-sort").value);
    }
  }
  who?.addEventListener("change", load);
  scopeSel?.addEventListener("change", load);
  nurseSel?.addEventListener("change", load);
  $("#fu-sort").addEventListener("change", (e) => table?.setSort("due_at", e.target.value));
  // Refresh after changes made anywhere (worklist bulk action, patient drawer, other pages).
  const off = on((topic) => { if (topic === "data" || topic === "followups") load(); });
  await load();
  return () => { off(); table?.destroy(); };
}
