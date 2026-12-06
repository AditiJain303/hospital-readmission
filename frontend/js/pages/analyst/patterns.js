import { api } from "../../api.js";
import { num, pct, esc, ageLabel } from "../../format.js";
import { skeleton, errorState, emptyState } from "../../components/states.js";
import { exportMenu } from "../../components/exportMenu.js";
import { makeChart, colors, canvasImage } from "../../charts.js";
import { makeTable, numCol } from "../../table.js";

// Age band and primary diagnosis group are single-choice filters (the API rejects more than one value).
const SINGLE = new Set(["age", "diag_group"]);

export async function render(main) {
  let tab = "combos", combos = null, comboTable = null, profiles = null, factors = null, cohort = null;
  const filters = { age: [], diag_group: [], discharge_destination: [], prior_inpatient: "", los_min: 1, los_max: 14, meds_min: 0, meds_max: 6 };
  let timer = null;

  main.innerHTML = `
    <header class="page-head">
      <div class="page-head__text">
        <h1>Patterns</h1>
        <p>Diagnosis combinations and patient cohorts that return more often than average, and the factors the model leans on most.</p>
      </div>
      <div class="page-head__actions" data-export></div>
    </header>
    <div class="subtabs" role="tablist" aria-label="Pattern views">
      <button role="tab" type="button" id="t-combos" aria-controls="p-combos" aria-selected="true">Diagnosis combinations</button>
      <button role="tab" type="button" id="t-cohort" aria-controls="p-cohort" aria-selected="false" tabindex="-1">Cohort explorer</button>
    </div>
    <section role="tabpanel" id="p-combos" aria-labelledby="t-combos">
      <div class="table-wrap">
        <div class="table-toolbar">
          <label class="field-label" for="min-n">Minimum patients</label>
          <input id="min-n" class="input input--num" type="number" value="100" min="20" step="10">
          <span class="spacer"></span><span class="small muted" data-combo-count></span>
        </div>
        <div data-combo-state></div><div data-combo-table></div>
      </div>
      <p class="caption">Diagnosis groups across the first three recorded diagnoses. Lift is the combination's readmission rate divided by the overall rate.</p>
    </section>
    <section role="tabpanel" id="p-cohort" aria-labelledby="t-cohort" hidden>
      <div class="grid-aside">
        <div class="band filters" data-filters aria-label="Cohort filters"></div>
        <div class="panel" data-compare></div>
      </div>
    </section>

    <div class="section grid-2">
      <div>
        <div class="section-head"><h2>High-risk profiles</h2></div>
        <div class="table-wrap" data-profiles></div>
        <p class="caption">The 10 most common combinations of age band, primary diagnosis and prior stays among patients scored High.</p>
      </div>
      <figure class="chart" style="align-self:start">
        <h3>Risk factors the model relies on most</h3>
        <div class="chart__canvas chart__canvas--tall"><canvas data-factors role="img" aria-label="Global feature importance"></canvas></div>
        <figcaption data-factors-cap>Global feature importance across all patients.</figcaption>
      </figure>
    </div>`;
  const $ = (s) => main.querySelector(s);

  // Tabs (arrow keys move between them)
  const tabs = [$("#t-combos"), $("#t-cohort")];
  const select = (t) => {
    tabs.forEach((x) => { const on = x === t; x.setAttribute("aria-selected", on); x.tabIndex = on ? 0 : -1; $(`#${x.getAttribute("aria-controls")}`).hidden = !on; });
    tab = t.id === "t-combos" ? "combos" : "cohort";
    if (tab === "cohort" && !cohort) initCohort();
  };
  tabs.forEach((t, i) => {
    t.addEventListener("click", () => select(t));
    t.addEventListener("keydown", (e) => { if (e.key === "ArrowRight" || e.key === "ArrowLeft") { const n = tabs[(i + 1) % 2]; n.focus(); select(n); } });
  });

  /* Diagnosis combinations */
  async function loadCombos() {
    const st = $("[data-combo-state]"), el = $("[data-combo-table]");
    if (!comboTable) skeleton(st, 8, 5);
    try { combos = await api.diagnosisCombos({ min_n: Number($("#min-n").value) || 20 }); } catch (err) { el.hidden = true; errorState(st, err, loadCombos); return; }
    st.innerHTML = ""; el.hidden = false;
    $("[data-combo-count]").textContent = `${combos.rows.length} combinations · overall rate ${pct(combos.overall_rate)}`;
    if (comboTable) { comboTable.replaceData(combos.rows); return; }
    comboTable = await makeTable(el, {
      data: combos.rows, height: "480px", initialSort: [{ column: "lift", dir: "desc" }],
      columns: [
        { title: "Diagnosis combination", field: "combination", minWidth: 280 },
        numCol("Patients", "n", num, { width: 110 }),
        numCol("Readmission rate", "readmission_rate", (v) => pct(v), { width: 150 }),
        numCol("Lift vs overall", "lift", (v) => `<span style="${v >= 1.2 ? "font-weight:600;color:var(--tier-med-text)" : ""}">${v.toFixed(2)}×</span>`, { width: 140 }),
        numCol("Average predicted risk", "avg_risk", (v) => pct(v), { width: 170 }),
      ],
    });
  }
  $("#min-n").addEventListener("change", loadCombos);

  /* Cohort explorer */
  async function initCohort() {
    const box = $("[data-filters]");
    skeleton(box, 4, 2);
    let opts;
    try { opts = await api.cohortOptions(); } catch (err) { errorState(box, err, initCohort); return; }
    cohort = true;
    const chips = (key, values, fmt = (v) => v) => `<div class="chips" data-chips="${key}">${values.map((v) => `<button type="button" class="chip" aria-pressed="false" data-v="${esc(v)}">${esc(fmt(v))}</button>`).join("")}</div>`;
    box.innerHTML = `
      <div><span class="field-label">Age band</span>${chips("age", opts.age, ageLabel)}</div>
      <div><span class="field-label">Primary diagnosis group</span>${chips("diag_group", opts.diag_group)}</div>
      <div class="field"><label for="c-inp">Prior inpatient stays</label>
        <select id="c-inp" class="select"><option value="">Any</option><option value="0">None</option><option value="1">1</option><option value="2+">2 or more</option></select></div>
      <div><span class="field-label">Length of stay: <span data-los></span></span><div class="slider" data-los-slider style="margin:14px 8px 4px"></div></div>
      <div><span class="field-label">Diabetes medications prescribed: <span data-meds></span></span><div class="slider" data-meds-slider style="margin:14px 8px 4px"></div></div>
      <div><span class="field-label">Discharge destination</span>${chips("discharge_destination", opts.discharge_destination)}</div>
      <div><button class="btn btn--sm" type="button" data-reset>Clear filters</button></div>`;
    box.querySelectorAll("[data-chips]").forEach((g) => g.addEventListener("click", (e) => {
      const b = e.target.closest(".chip"); if (!b) return;
      const on = b.getAttribute("aria-pressed") !== "true";
      const arr = filters[g.dataset.chips];
      if (SINGLE.has(g.dataset.chips)) {
        // Single choice: picking a chip clears the rest of its group; picking it again clears it.
        g.querySelectorAll(".chip").forEach((c) => c.setAttribute("aria-pressed", "false"));
        arr.length = 0;
      }
      b.setAttribute("aria-pressed", on);
      if (on) arr.push(b.dataset.v); else if (arr.includes(b.dataset.v)) arr.splice(arr.indexOf(b.dataset.v), 1);
      queue();
    }));
    box.querySelector("#c-inp").addEventListener("change", (e) => { filters.prior_inpatient = e.target.value; queue(); });
    const range = (sel, lblSel, min, max, kMin, kMax, unit) => {
      const s = box.querySelector(sel);
      window.noUiSlider.create(s, { start: [filters[kMin], filters[kMax]], step: 1, connect: true, range: { min, max } });
      s.querySelectorAll(".noUi-handle").forEach((h, i) => h.setAttribute("aria-label", `${i ? "Maximum" : "Minimum"} ${unit}`));
      const lbl = box.querySelector(lblSel);
      s.noUiSlider.on("update", ([a, b]) => { filters[kMin] = Math.round(a); filters[kMax] = Math.round(b); lbl.textContent = `${filters[kMin]}–${filters[kMax]}${unit === "days" ? " days" : ""}`; });
      s.noUiSlider.on("change", queue);
      return s;
    };
    const los = range("[data-los-slider]", "[data-los]", 1, 14, "los_min", "los_max", "days");
    const meds = range("[data-meds-slider]", "[data-meds]", 0, 6, "meds_min", "meds_max", "medications");
    box.querySelector("[data-reset]").addEventListener("click", () => {
      Object.assign(filters, { age: [], diag_group: [], discharge_destination: [], prior_inpatient: "" });
      box.querySelectorAll(".chip").forEach((c) => c.setAttribute("aria-pressed", "false"));
      box.querySelector("#c-inp").value = "";
      los.noUiSlider.set([1, 14]); meds.noUiSlider.set([0, 6]);
      queue();
    });
    loadCohort();
  }
  function queue() { clearTimeout(timer); timer = setTimeout(loadCohort, 200); }
  async function loadCohort() {
    const el = $("[data-compare]");
    let res;
    try { res = await api.cohorts({ ...filters }); } catch (err) { errorState(el, err, loadCohort); return; }
    cohort = res;
    const col = (title, s) => {
      const t = s.tier_counts, n = s.n || 1;
      return `<div class="compare__col"><h3>${title}</h3><dl>
        <div><dt>Patients</dt><dd>${num(s.n)}</dd></div>
        <div><dt>30-day readmission rate</dt><dd>${pct(s.readmission_rate)}</dd></div>
        <div><dt>Average predicted risk</dt><dd>${pct(s.avg_risk)}</dd></div>
        <div><dt>Tier mix</dt>
          <div class="mix" aria-hidden="true"><i class="h" style="width:${(t.High / n) * 100}%"></i><i class="m" style="width:${(t.Medium / n) * 100}%"></i><i class="l" style="width:${(t.Low / n) * 100}%"></i></div>
          <div class="mix-legend">High ${pct(t.High / n, 0)} · Medium ${pct(t.Medium / n, 0)} · Low ${pct(t.Low / n, 0)}</div></div>
      </dl></div>`;
    };
    if (!res.cohort.n) { emptyState(el, "No patients match these filters", "Remove a filter to widen the cohort."); return; }
    const diff = res.cohort.readmission_rate - res.everyone.readmission_rate;
    el.innerHTML = `<div class="compare">${col("This cohort", res.cohort)}${col("Everyone", res.everyone)}</div>
      <p class="caption" style="padding:0 24px 20px">This cohort is readmitted ${Math.abs(diff) < 0.005 ? "at about the same rate as" : `${(Math.abs(diff) * 100).toFixed(1)} percentage points ${diff > 0 ? "more" : "less"} often than`} everyone.${res.cohort.n < 300 ? " Under 300 patients: treat the difference with caution." : ""}</p>`;
  }

  /* Profiles + factors */
  async function loadBottom() {
    const pEl = $("[data-profiles]");
    skeleton(pEl, 6, 4);
    try { [profiles, factors] = await Promise.all([api.profiles(), api.factors()]); } catch (err) { errorState(pEl, err, loadBottom); return; }
    pEl.innerHTML = `<table class="mini-table" style="margin:0"><thead><tr><th style="padding-left:16px">Age</th><th>Primary diagnosis</th><th>Prior stays</th><th class="num">High-tier patients</th><th class="num" style="padding-right:16px">Readmitted</th></tr></thead><tbody>
      ${profiles.map((p) => `<tr><td style="padding-left:16px">${ageLabel(p.age_band)}</td><td>${esc(p.diag_group)}</td><td>${esc(p.prior_inpatient)}</td><td class="num">${num(p.n)} <span class="muted small">(${pct(p.share_of_high, 0)})</span></td><td class="num" style="padding-right:16px">${pct(p.readmission_rate, 0)}</td></tr>`).join("")}
    </tbody></table>`;
    const c = colors();
    const top = factors.factors.slice(0, 12);
    makeChart($("[data-factors]"), {
      type: "bar",
      data: { labels: top.map((f) => f.feature), datasets: [{ data: top.map((f) => f.importance), backgroundColor: c.teal, barThickness: 14 }] },
      options: { indexAxis: "y", scales: { x: { grid: { color: "#EEF2F4" }, border: { display: false }, ticks: { callback: (v) => v.toFixed(2) } }, y: { grid: { display: false } } },
        plugins: { tooltip: { callbacks: { label: (it) => `Importance ${it.raw.toFixed(3)}` } } } },
    });
    $("[data-factors-cap]").textContent = `Global feature importance (${factors.method.toLowerCase()}). Shows what the model uses, not what causes readmission.`;
  }

  exportMenu($("[data-export]"), {
    getCsv: () => (tab === "combos"
      ? { filename: "diagnosis-combinations.csv", rows: comboTable ? comboTable.getData("active") : [] }
      : { filename: "cohort-vs-everyone.csv", rows: cohort?.cohort ? [{ group: "This cohort", filters: JSON.stringify(filters), ...flat(cohort.cohort) }, { group: "Everyone", ...flat(cohort.everyone) }] : [] }),
    getPdf: () => ({
      title: "Patterns", subtitle: "Diagnosis combinations with the highest lift, high-risk profiles and the model's most-used factors.",
      images: [{ url: canvasImage($("[data-factors]")), w: 560, h: 340, caption: "Global feature importance." }],
      table: { head: ["Diagnosis combination", "Patients", "Readmission", "Lift", "Avg risk"],
        body: (combos?.rows || []).slice().sort((a, b) => b.lift - a.lift).slice(0, 15).map((r) => [r.combination, num(r.n), pct(r.readmission_rate), `${r.lift.toFixed(2)}x`, pct(r.avg_risk)]), numeric: [1, 2, 3, 4] },
    }),
  });

  await Promise.all([loadCombos(), loadBottom()]);
  return () => { clearTimeout(timer); comboTable?.destroy(); };
}

const flat = (s) => ({ n: s.n, readmission_rate: s.readmission_rate, avg_risk: s.avg_risk, high: s.tier_counts.High, medium: s.tier_counts.Medium, low: s.tier_counts.Low });
