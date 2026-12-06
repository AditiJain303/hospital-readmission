import { api } from "../../api.js";
import { state, on, todayIso, loadCalendar } from "../../state.js";
import { num, pct, dateShort, dateMed, ageLabel, esc } from "../../format.js";
import { statStrip } from "../../components/statBlock.js";
import { skeleton, errorState, toast } from "../../components/states.js";
import { exportMenu, newPdf, pdfSection, finishPdf } from "../../components/exportMenu.js";
import { makeChart, colors, pctAxis, catAxis, canvasImage, chartImage } from "../../charts.js";
import { getModelInfo } from "../../router.js";
import { missedChartConfig, missedHeadline, DIMENSIONS as MISSED_DIMS } from "./missed.js";
import { recallChartConfig, flag, GROUPINGS } from "./subgroups.js";

export async function render(main) {
  const info = await getModelInfo();
  await loadCalendar(api);
  const today = todayIso();
  let range = [info?.first_date, today];   // up to the ACTUAL today, so new registrations are included
  let data = null;

  main.innerHTML = `
    <header class="page-head">
      <div class="page-head__text">
        <h1>Overview</h1>
        <p>Readmissions, risk tiers and follow-up activity for the selected discharge dates.</p>
      </div>
      <div class="page-head__actions">
        <div data-export></div>
        <button class="btn btn--primary" type="button" data-report><i data-lucide="file-text"></i>Monthly report</button>
      </div>
    </header>
    <div class="band controls">
      <div class="field"><label for="ov-range">Discharge dates</label><input id="ov-range" class="input" style="width:260px"></div>
      
    </div>
    <div data-body class="section"></div>`;
  const $ = (s) => main.querySelector(s);

  const fp = window.flatpickr($("#ov-range"), {
    mode: "range", dateFormat: "Y-m-d", altInput: true, altFormat: "j M Y", defaultDate: range,
    minDate: info?.first_date, maxDate: today,
    onClose: (dates, str, inst) => {
      if (dates.length === 2) { range = dates.map((d) => inst.formatDate(d, "Y-m-d")); load(); }
    },
  });
  fp.altInput.classList.add("input"); fp.altInput.style.width = "260px";
  fp.altInput.setAttribute("aria-label", "Discharge dates (simulated)");

  async function load() {
    const body = $("[data-body]");
    skeleton(body, 6, 5);
    try { data = await api.overview({ from: range[0], to: range[1] }); } catch (err) { errorState(body, err, load); return; }
    const d = data, c = colors();
    const ops = d.operations || {};
    body.innerHTML = `
      <section class="live-ops" aria-labelledby="ops-h">
        <h2 id="ops-h" class="section-head">Live operations <span class="small muted">as of ${esc(String(ops.as_of || "").replace("T", " ").slice(0, 16))} · updates with every registration, assignment and deletion</span></h2>
        ${statStrip([
          { label: "Follow-ups assigned", value: num(ops.followups_assigned), context: "Not started yet" },
          { label: "In progress", value: num(ops.followups_in_progress), context: "Contact attempted or made" },
          { label: "Completed", value: num(ops.followups_done), context: `of ${num(ops.followups_total)} follow-ups` },
          { label: "Overdue", value: num(ops.followups_overdue), warn: ops.followups_overdue > 0, context: "Open and past due" },
          { label: "Registered in the app", value: num(ops.registered_encounters), context: `${num(ops.registered_incomplete)} awaiting data · ${num(ops.deleted_encounters)} deleted` },
        ])}
      </section>
      ${d.outcome_pending ? `<p class="small muted" style="margin:12px 0 0">${num(d.outcome_pending)} encounter${d.outcome_pending === 1 ? "" : "s"} in this range ${d.outcome_pending === 1 ? "has" : "have"} no 30-day outcome yet; ${d.outcome_pending === 1 ? "it is" : "they are"} counted in totals and tiers but not in readmission rates.</p>` : ""}
      <h2 class="section-head" style="margin-top:24px">Selected discharge dates</h2>
      ${statStrip([
        { label: "Encounters", value: num(d.n), context: `${dateMed(d.from)} to ${dateMed(d.to)}` },
        { label: "30-day readmission rate", value: pct(d.readmission_rate), context: `${num(d.readmitted)} patients returned` },
        { label: "High-tier share", value: pct(d.high_share), context: `${num(d.tiers[0].n)} patients scored High` },
        { label: "Follow-ups completed", value: num(d.followups_completed), context: `of ${num(d.followups_eligible)} high and medium risk (simulated)` },
        { label: "High tier: contacted vs not", value: `${pct(d.high_contacted.readmission_rate, 0)} vs ${pct(d.high_not_contacted.readmission_rate, 0)}`, context: "Readmission rate (simulated contact)" },
      ])}
      <div class="section">
        <figure class="chart">
          <h3>30-day readmission rate by week</h3>
          <div class="chart__canvas"><canvas data-c="weekly" role="img" aria-label="Weekly readmission rate"></canvas></div>
          <figcaption>Share of each week's discharges readmitted within 30 days. Dashed line: overall rate for the period (${pct(d.readmission_rate)}).</figcaption>
        </figure>
      </div>
      <div class="section grid-2">
        <figure class="chart">
          <h3>Patients by risk tier</h3>
          <div class="chart__canvas chart__canvas--short"><canvas data-c="tiers" role="img" aria-label="Patients by tier"></canvas></div>
          <figcaption>Number of discharges in each tier. High is set to the top ~10% of risk.</figcaption>
        </figure>
        <figure class="chart">
          <h3>Readmission rate per tier</h3>
          <div class="chart__canvas chart__canvas--short"><canvas data-c="tierrate" role="img" aria-label="Readmission rate per tier"></canvas></div>
          <figcaption>Actual 30-day readmission rate within each tier. The tiers separate risk: High returns about ${(d.tiers[0].readmission_rate / d.tiers[2].readmission_rate).toFixed(1)}× as often as Low.</figcaption>
        </figure>
      </div>`;

    const overall = d.readmission_rate;
    makeChart(body.querySelector('[data-c="weekly"]'), {
      type: "line",
      data: { labels: d.weekly.map((w) => `w/c ${dateShort(w.week_start)}`), datasets: [{ data: d.weekly.map((w) => w.readmission_rate), borderColor: c.navy, pointRadius: 3, pointBackgroundColor: c.navy }] },
      options: {
        scales: { x: catAxis(), y: pctAxis(0.2) },
        plugins: {
          tooltip: { callbacks: { label: (it) => `${pct(it.raw)} of ${num(d.weekly[it.dataIndex].n)} discharges` } },
          annotation: { annotations: { o: { type: "line", yMin: overall, yMax: overall, borderColor: c.ink6, borderDash: [4, 4], borderWidth: 1,
            label: { display: true, content: `Overall ${pct(overall)}`, position: "end", backgroundColor: "transparent", color: c.ink6, yAdjust: -10, font: { size: 11 } } } } },
        },
      },
    });
    const tierColors = [c.high, c.med, c.low];
    makeChart(body.querySelector('[data-c="tiers"]'), {
      type: "bar",
      data: { labels: d.tiers.map((t) => t.tier), datasets: [{ data: d.tiers.map((t) => t.n), backgroundColor: c.navy, barThickness: 22 }] },
      options: { indexAxis: "y", scales: { x: { grid: { color: "#EEF2F4" }, border: { display: false } }, y: catAxis() },
        plugins: { tooltip: { callbacks: { label: (it) => `${num(it.raw)} patients (${pct(it.raw / d.n)})` } } } },
    });
    makeChart(body.querySelector('[data-c="tierrate"]'), {
      type: "bar",
      data: { labels: d.tiers.map((t) => t.tier), datasets: [{ data: d.tiers.map((t) => t.readmission_rate), backgroundColor: tierColors, barThickness: 44 }] },
      options: { scales: { x: catAxis(), y: pctAxis(0.35) },
        plugins: { tooltip: { callbacks: { label: (it) => `${pct(it.raw)} readmitted` } },
          annotation: { annotations: { o: { type: "line", yMin: overall, yMax: overall, borderColor: c.ink6, borderDash: [4, 4], borderWidth: 1,
            label: { display: true, content: `Overall ${pct(overall)}`, position: "end", backgroundColor: "transparent", color: c.ink6, yAdjust: -10, font: { size: 11 } } } } } } },
    });
  }

  const numbers = () => [["Encounters", num(data.n)], ["30-day readmission rate", pct(data.readmission_rate)],
    ["High-tier share", pct(data.high_share)], ["Follow-ups completed (simulated)", num(data.followups_completed)]];
  const overviewSection = () => ({
    title: "Overview", subtitle: `Discharges ${dateMed(range[0])} to ${dateMed(range[1])}.`, numbers: numbers(),
    images: [
      { url: canvasImage(main.querySelector('[data-c="weekly"]')), w: 900, h: 300, caption: "30-day readmission rate by week." },
      { url: canvasImage(main.querySelector('[data-c="tierrate"]')), w: 900, h: 360, caption: "Readmission rate per risk tier." },
    ],
    table: { head: ["Tier", "Patients", "Readmission rate"], body: data.tiers.map((t) => [t.tier, num(t.n), pct(t.readmission_rate)]), numeric: [1, 2] },
  });

  exportMenu($("[data-export]"), {
    getCsv: () => ({ filename: `overview-weekly-${range[0]}-${range[1]}.csv`, rows: data.weekly.map((w) => ({ week_start: w.week_start, discharges: w.n, readmission_rate: w.readmission_rate.toFixed(4) })) }),
    getPdf: overviewSection,
  });

  $("[data-report]").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    toast("Building the monthly report…");
    try {
      const [missed, ...subs] = await Promise.all([api.missed({ from: range[0], to: range[1] }), api.subgroups({ group: "age" }), api.subgroups({ group: "diagnosis" })]);
      const doc = newPdf();
      pdfSection(doc, overviewSection(), true);
      const mImgs = [];
      for (const dim of MISSED_DIMS) mImgs.push({ url: await chartImage(missedChartConfig(missed.breakdowns[dim.key]), 900, 300), w: 900, h: 300, caption: `Missed cases vs all readmissions by ${dim.label.toLowerCase()}.` });
      pdfSection(doc, {
        title: "Missed readmissions", subtitle: missedHeadline(missed).replace(/<[^>]+>/g, ""),
        numbers: [["Readmitted within 30 days", num(missed.readmitted_n)], ["Scored Low (missed)", num(missed.missed_n)], ["Share missed", pct(missed.missed_n / missed.readmitted_n)]],
        images: mImgs.slice(0, 2),
      });
      for (const [i, s] of subs.entries()) {
        const g = GROUPINGS.find((x) => x.key === ["age", "diagnosis"][i]);
        pdfSection(doc, {
          title: `Subgroups: ${g.label.toLowerCase()}`, subtitle: `Overall recall ${pct(s.overall.recall)}. Groups with recall more than 10 points below overall are flagged; groups under 300 patients are too small to judge.`,
          images: [{ url: await chartImage(recallChartConfig(s.rows, s.overall), 900, 300), w: 900, h: 300, caption: "Recall by group; dashed line is overall recall." }],
          table: { head: ["Group", "n", "Readmission", "Recall", "Precision", "FNR", "ROC-AUC", "Flag"],
            body: s.rows.map((r) => [r.group.startsWith("[") ? ageLabel(r.group) : r.group, num(r.n), pct(r.readmission_rate), pct(r.recall), pct(r.precision), pct(r.fnr), r.roc_auc?.toFixed(2) ?? "–", flag(r, s.overall).text]), numeric: [1, 2, 3, 4, 5, 6] },
        });
      }
      finishPdf(doc, `monthly-report-${range[0]}-${range[1]}.pdf`);
    } catch (err) {
      toast(`Report failed: ${err.message}`);
    } finally { btn.disabled = false; }
  });

  const off = on((topic) => { if (topic === "data") load(); });
  const onVisible = () => { if (!document.hidden) load(); };
  document.addEventListener("visibilitychange", onVisible);
  await load();
  return () => { off(); document.removeEventListener("visibilitychange", onVisible); fp.destroy(); };
}
