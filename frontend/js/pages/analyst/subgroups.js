import { api } from "../../api.js";
import { num, pct, esc, ageLabel } from "../../format.js";
import { skeleton, errorState } from "../../components/states.js";
import { exportMenu } from "../../components/exportMenu.js";
import { makeChart, colors, pctAxis, catAxis, canvasImage } from "../../charts.js";
import { makeTable, numCol, htmlCol } from "../../table.js";
import { getModelInfo } from "../../router.js";

export const GROUPINGS = [
  { key: "age", label: "Age band" },
  { key: "sex", label: "Sex" },
  { key: "race", label: "Race" },
  { key: "admission_type", label: "Admission type" },
  { key: "diagnosis", label: "Primary diagnosis" },
];
const MIN_N = 300;
const GAP = 0.10;
const label = (g) => (g.startsWith("[") ? ageLabel(g) : g);

export function flag(r, overall) {
  if (r.n < MIN_N) return { text: "Too small to judge", cls: "badge--muted" };
  if (r.recall != null && r.recall < overall.recall - GAP) return { text: `Recall ${Math.round((overall.recall - r.recall) * 100)} pts below overall`, cls: "badge--warn" };
  return { text: "", cls: "" };
}

export function recallChartConfig(rows, overall) {
  const c = colors();
  return {
    type: "bar",
    data: {
      labels: rows.map((r) => label(r.group)),
      datasets: [{
        label: "Recall", data: rows.map((r) => r.recall),
        backgroundColor: rows.map((r) => (r.n < MIN_N ? "#C9D3D9" : flag(r, overall).cls === "badge--warn" ? c.med : c.navy)),
        maxBarThickness: 48,
      }],
    },
    options: {
      scales: { x: { ...catAxis(), ticks: { autoSkip: false, maxRotation: 40 } }, y: pctAxis(1) },
      plugins: {
        tooltip: { callbacks: { label: (it) => { const r = rows[it.dataIndex]; return `Recall ${pct(r.recall)} · n = ${num(r.n)}`; } } },
        annotation: { annotations: {
          o: { type: "line", yMin: overall.recall, yMax: overall.recall, borderColor: c.teal, borderWidth: 2, borderDash: [6, 4],
            label: { display: true, content: `Overall ${pct(overall.recall, 0)}`, position: "end", backgroundColor: c.teal, color: "#fff", font: { size: 11, weight: "600" }, padding: 4 } },
          g: { type: "line", yMin: overall.recall - GAP, yMax: overall.recall - GAP, borderColor: c.med, borderWidth: 1, borderDash: [2, 3] },
        } },
      },
    },
  };
}

export async function render(main) {
  const info = await getModelInfo();
  let group = "age", data = null, table = null;
  main.innerHTML = `
    <header class="page-head">
      <div class="page-head__text">
        <h1>Subgroups & fairness</h1>
        <p>How well the model finds patients who return, group by group. A large recall gap means one group's readmissions are missed more often.</p>
      </div>
      <div class="page-head__actions" data-export></div>
    </header>
    <div class="segmented" role="group" aria-label="Group by">${GROUPINGS.map((g) =>
      `<button type="button" data-g="${g.key}" aria-pressed="${g.key === group}">${g.label}</button>`).join("")}</div>
    <div data-body class="section"></div>`;
  const $ = (s) => main.querySelector(s);
  main.querySelectorAll("[data-g]").forEach((b) => b.addEventListener("click", () => {
    group = b.dataset.g;
    main.querySelectorAll("[data-g]").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
    load();
  }));

  async function load() {
    const body = $("[data-body]");
    table?.destroy(); table = null;
    skeleton(body, 6, 7);
    try { data = await api.subgroups({ group }); } catch (err) { errorState(body, err, load); return; }
    const o = data.overall;
    const flagged = data.rows.filter((r) => flag(r, o).cls === "badge--warn");
    body.innerHTML = `
      <p class="muted">Overall: recall ${pct(o.recall)}, precision ${pct(o.precision)}, ROC-AUC ${o.roc_auc.toFixed(2)} on ${num(o.n)} held-out discharges.
        ${flagged.length ? `<b style="color:var(--tier-med-text)">${flagged.length} group${flagged.length > 1 ? "s" : ""} flagged: ${esc(flagged.map((r) => label(r.group)).join(", "))}.</b>` : "No group has recall more than 10 points below overall."}</p>
      <div class="section table-wrap"><div data-table></div></div>
      <figure class="chart section">
        <h3>Recall by ${GROUPINGS.find((g) => g.key === group).label.toLowerCase()}</h3>
        <div class="chart__canvas"><canvas data-chart role="img" aria-label="Recall by group"></canvas></div>
        <figcaption>Share of each group's 30-day readmissions the model flags (risk at or above the ${pct(info?.threshold ?? 0.37, 0)} threshold). Teal line: overall recall. Amber bars: more than 10 points below overall. Grey bars: fewer than ${MIN_N} patients.</figcaption>
      </figure>`;
    table = await makeTable(body.querySelector("[data-table]"), {
      data: data.rows, index: "group",
      columns: [
        { title: "Group", field: "group", minWidth: 160, formatter: (c) => esc(label(c.getValue())) },
        numCol("n", "n", num, { width: 90 }),
        numCol("Readmission rate", "readmission_rate", (v) => pct(v), { width: 130 }),
        numCol("Recall", "recall", (v) => pct(v), { width: 100 }),
        numCol("Precision", "precision", (v) => pct(v), { width: 100 }),
        numCol("False-negative rate", "fnr", (v) => pct(v), { width: 140 }),
        numCol("ROC-AUC", "roc_auc", (v) => (v == null ? "–" : v.toFixed(2)), { width: 100 }),
        htmlCol("", "group", (v, r) => { const f = flag(r, o); return f.text ? `<span class="badge ${f.cls}">${f.cls === "badge--warn" ? '<i data-lucide="triangle-alert"></i>' : ""}${esc(f.text)}</span>` : ""; }, { minWidth: 200, headerSort: false }),
      ],
    });
    table.on("renderComplete", () => window.lucide?.createIcons({ attrs: { "stroke-width": 1.5 } }));
    window.lucide?.createIcons({ attrs: { "stroke-width": 1.5 } });
    makeChart(body.querySelector("[data-chart]"), recallChartConfig(data.rows, o));
  }

  exportMenu($("[data-export]"), {
    getCsv: () => ({ filename: `subgroups-${group}.csv`, rows: data.rows.map((r) => ({ ...r, flag: flag(r, data.overall).text })) }),
    getPdf: () => ({
      title: `Subgroups: ${GROUPINGS.find((g) => g.key === group).label.toLowerCase()}`,
      subtitle: `Overall recall ${pct(data.overall.recall)}. Flags: recall more than 10 points below overall; under ${MIN_N} patients is too small to judge.`,
      numbers: [["Discharges", num(data.overall.n)], ["Overall recall", pct(data.overall.recall)], ["Overall precision", pct(data.overall.precision)], ["ROC-AUC", data.overall.roc_auc.toFixed(2)]],
      images: [{ url: canvasImage(main.querySelector("[data-chart]")), w: 900, h: 300, caption: "Recall by group; dashed line is overall recall." }],
      table: { head: ["Group", "n", "Readmission", "Recall", "Precision", "FNR", "ROC-AUC", "Flag"],
        body: data.rows.map((r) => [label(r.group), num(r.n), pct(r.readmission_rate), pct(r.recall), pct(r.precision), pct(r.fnr), r.roc_auc?.toFixed(2) ?? "–", flag(r, data.overall).text]), numeric: [1, 2, 3, 4, 5, 6] },
    }),
  });

  await load();
  return () => table?.destroy();
}
