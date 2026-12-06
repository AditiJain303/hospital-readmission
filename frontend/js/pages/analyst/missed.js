import { api } from "../../api.js";
import { todayIso, loadCalendar } from "../../state.js";
import { num, pct, ageLabel, sexLabel, dateMed } from "../../format.js";
import { riskCell } from "../../components/tierBadge.js";
import { skeleton, errorState, emptyState } from "../../components/states.js";
import { exportMenu } from "../../components/exportMenu.js";
import { openDrawer } from "../../components/drawer.js";
import { makeChart, colors, pctAxis, catAxis, canvasImage } from "../../charts.js";
import { makeTable, numCol, keyboardRows } from "../../table.js";
import { getModelInfo } from "../../router.js";
import { renderPatient } from "../coordinator/patient.js";

export const DIMENSIONS = [
  { key: "age", label: "Age band" },
  { key: "diag_group", label: "Primary diagnosis group" },
  { key: "discharge_destination", label: "Discharge destination" },
];
const OVER = 1.5;
const MIN_MISSED = 10;
export const isOver = (g) => g.ratio != null && g.ratio > OVER && g.missed_n >= MIN_MISSED;

export function missedHeadline(d) {
  return `<b>${num(d.missed_n)}</b> patients were readmitted within 30 days but scored Low: ${pct(d.missed_n / d.readmitted_n, 0)} of the ${num(d.readmitted_n)} who returned.`;
}

export function missedChartConfig(groups) {
  const c = colors();
  const label = (g) => (g.group.startsWith("[") ? ageLabel(g.group) : g.group);
  const ann = {};
  groups.forEach((g, i) => {
    if (isOver(g)) {
      ann[`b${i}`] = { type: "box", xMin: i - 0.48, xMax: i + 0.48, backgroundColor: c.medBg, borderWidth: 0, drawTime: "beforeDatasetsDraw",
        label: { display: true, content: `${g.ratio.toFixed(1)}×`, position: { x: "center", y: "start" }, color: "#8A5A12", font: { size: 11, weight: "600" } } };
    }
  });
  return {
    type: "bar",
    data: {
      labels: groups.map(label),
      datasets: [
        { label: "Missed (scored Low)", data: groups.map((g) => g.missed_share), backgroundColor: c.navy, categoryPercentage: 0.7, barPercentage: 0.9 },
        { label: "All 30-day readmissions", data: groups.map((g) => g.all_share), backgroundColor: c.muted, categoryPercentage: 0.7, barPercentage: 0.9 },
      ],
    },
    options: {
      scales: { x: { ...catAxis(), ticks: { autoSkip: false, maxRotation: 40, font: { size: 11 } } }, y: { ...pctAxis(), grace: "12%" } },
      plugins: {
        legend: { display: true, position: "top", align: "end", labels: { boxWidth: 10, boxHeight: 10 } },
        tooltip: { callbacks: { label: (it) => { const g = groups[it.dataIndex]; return it.datasetIndex === 0 ? `Missed: ${pct(g.missed_share)} (${num(g.missed_n)})` : `All readmissions: ${pct(g.all_share)} (${num(g.all_n)})`; } } },
        annotation: { annotations: ann },
      },
    },
  };
}

export async function render(main) {
  const info = await getModelInfo();
  await loadCalendar(api);
  const range = [info?.first_date, todayIso()];
  let data = null, table = null;
  main.innerHTML = `
    <header class="page-head">
      <div class="page-head__text">
        <h1>Missed readmissions</h1>
        <p>Patients who came back within 30 days although the model scored them Low. Look for groups the model under-serves.</p>
      </div>
      <div class="page-head__actions" data-export></div>
    </header>
    <div class="band controls">
      <div class="field"><label for="ms-range">Discharge dates</label><input id="ms-range" class="input" style="width:260px"></div>
      <p class="small muted" style="align-self:center;max-width:60ch">Only encounters whose 30-day outcome is known are analysed here.</p>
    </div>
    <div data-body class="section"></div>`;
  const $ = (s) => main.querySelector(s);
  const fp = window.flatpickr($("#ms-range"), {
    mode: "range", dateFormat: "Y-m-d", altInput: true, altFormat: "j M Y", defaultDate: range, minDate: info?.first_date, maxDate: todayIso(),
    onClose: (dates, s, inst) => { if (dates.length === 2) { range.splice(0, 2, ...dates.map((d) => inst.formatDate(d, "Y-m-d"))); load(); } },
  });
  fp.altInput.classList.add("input"); fp.altInput.style.width = "260px"; fp.altInput.setAttribute("aria-label", "Discharge dates");

  async function load() {
    const body = $("[data-body]");
    table?.destroy(); table = null;
    skeleton(body, 8, 5);
    try { data = await api.missed({ from: range[0], to: range[1] }); } catch (err) { errorState(body, err, load); return; }
    if (!data.missed_n) { emptyState(body, "No missed readmissions in this period"); return; }
    body.innerHTML = `
      <p class="headline">${missedHeadline(data)}</p>
      <div class="section grid-3">${DIMENSIONS.map((d) => `
        <figure class="chart">
          <h3>${d.label}</h3>
          <div class="chart__canvas"><canvas data-dim="${d.key}" role="img" aria-label="Missed vs all readmissions by ${d.label}"></canvas></div>
          <figcaption>Share of missed cases vs share of all readmissions. Shaded: missed more than ${OVER}× as often (at least ${MIN_MISSED} cases).</figcaption>
        </figure>`).join("")}
      </div>
      <div class="section">
        <div class="section-head"><h2>Missed cases</h2><p>Highest score first. Open a row for the full record.</p></div>
        <div class="table-wrap"><div data-table></div></div>
      </div>`;
    DIMENSIONS.forEach((d) => makeChart(body.querySelector(`[data-dim="${d.key}"]`), missedChartConfig(data.breakdowns[d.key])));
    table = await makeTable(body.querySelector("[data-table]"), {
      index: "encounter_id", data: data.cases, height: "520px", pagination: false,
      columns: [
        { title: "Discharged", field: "discharge_date", width: 120, formatter: (c) => dateMed(c.getValue()), cssClass: "num" },
        { title: "Encounter ID", field: "encounter_id", width: 130, cssClass: "num" },
        { title: "Age band", field: "age_band", width: 100, formatter: (c) => ageLabel(c.getValue()) },
        { title: "Sex", field: "sex", width: 90, formatter: (c) => sexLabel(c.getValue()) },
        { title: "Primary diagnosis", field: "diag_group", width: 160 },
        { title: "Discharged to", field: "discharge_destination", minWidth: 180 },
        numCol("Prior stays", "prior_inpatient", null, { width: 110 }),
        numCol("Length of stay", "length_of_stay", (v) => `${v} d`, { width: 120 }),
        numCol("Risk", "probability", riskCell, { width: 150 }),
      ],
    });
    keyboardRows(table, (r) => openDrawer({
      label: `Missed case · encounter ${r.encounter_id}`, fullPageHref: `#/analyst/patient/${r.encounter_id}`,
      render: (b) => renderPatient(b, r.encounter_id, { readOnly: true }),
    }));
  }

  exportMenu($("[data-export]"), {
    getCsv: () => ({ filename: `missed-readmissions-${range[0]}-${range[1]}.csv`, rows: table ? table.getData("active") : [] }),
    getPdf: () => ({
      title: "Missed readmissions", subtitle: missedHeadline(data).replace(/<[^>]+>/g, ""),
      numbers: [["Readmitted within 30 days", num(data.readmitted_n)], ["Scored Low (missed)", num(data.missed_n)], ["Share missed", pct(data.missed_n / data.readmitted_n)]],
      images: DIMENSIONS.slice(0, 2).map((d) => ({ url: canvasImage(main.querySelector(`[data-dim="${d.key}"]`)), w: 400, h: 260, caption: `Missed vs all readmissions by ${d.label.toLowerCase()}.` })),
      table: { head: ["Encounter", "Age", "Diagnosis", "Discharged to", "Risk"], body: data.cases.slice(0, 15).map((r) => [r.encounter_id, ageLabel(r.age_band), r.diag_group, r.discharge_destination, pct(r.probability)]), numeric: [4] },
    }),
  });

  await load();
  return () => { fp.destroy(); table?.destroy(); };
}
