import { icons, toast } from "./states.js";
import { SIM_TODAY } from "../config.js";
import { state, todayIso } from "../state.js";

/**
 * Export menu: CSV of the current table and a one-page PDF summary.
 * getCsv(): {filename, rows: [{...}]}
 * getPdf(): {title, subtitle, numbers: [[label, value]], images: [dataUrl], table: {head, body}, note}
 */
export function exportMenu(el, { getCsv, getPdf }) {
  el.classList.add("export");
  el.innerHTML = `
    <button class="btn" type="button" aria-haspopup="menu" aria-expanded="false"><i data-lucide="download"></i>Export<i data-lucide="chevron-down"></i></button>
    <div class="menu" role="menu" hidden>
      ${getCsv ? `<button role="menuitem" type="button" data-csv><i data-lucide="table"></i>Table as CSV</button>` : ""}
      ${getPdf ? `<button role="menuitem" type="button" data-pdf><i data-lucide="file-text"></i>One-page PDF summary</button>` : ""}
    </div>`;
  const btn = el.querySelector("button");
  const menu = el.querySelector(".menu");
  const set = (open) => { menu.hidden = !open; btn.setAttribute("aria-expanded", String(open)); if (open) menu.querySelector("button").focus(); };
  btn.addEventListener("click", () => set(menu.hidden));
  menu.addEventListener("keydown", (e) => { if (e.key === "Escape") { set(false); btn.focus(); } });
  document.addEventListener("click", (e) => { if (!el.contains(e.target)) set(false); });
  el.querySelector("[data-csv]")?.addEventListener("click", () => { set(false); downloadCsv(getCsv()); });
  el.querySelector("[data-pdf]")?.addEventListener("click", async () => {
    set(false);
    const spec = await getPdf();
    const doc = newPdf();
    pdfSection(doc, spec, true);
    finishPdf(doc, `${slug(spec.title)}-${todayIso()}.pdf`);
  });
  icons();
}

const slug = (s) => s.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/(^-|-$)/g, "");

export function downloadCsv({ filename, rows }) {
  if (!rows?.length) { toast("Nothing to export: the table is empty."); return; }
  const blob = new Blob([window.Papa.unparse(rows)], { type: "text/csv;charset=utf-8" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

const NAVY = [11, 60, 93], INK = [27, 39, 48], INK6 = [80, 96, 107], LINE = [217, 226, 231];

export function newPdf() {
  const { jsPDF } = window.jspdf;
  return new jsPDF({ unit: "pt", format: "a4" });
}

export function pdfSection(doc, spec, first) {
  if (!first) doc.addPage();
  const W = doc.internal.pageSize.getWidth();
  const M = 40;
  doc.setFillColor(...NAVY);
  doc.rect(0, 0, W, 54, "F");
  doc.setTextColor(255, 255, 255);
  doc.setFont("times", "bold"); doc.setFontSize(13);
  doc.text("Vita-Care Bridge", M, 33);
  doc.setFont("helvetica", "normal"); doc.setFontSize(9);
  doc.text(`Generated ${new Date().toLocaleDateString("en-GB")} · dataset dates simulated to ${state.calendar?.sim_today || SIM_TODAY}`, W - M, 33, { align: "right" });

  let y = 88;
  doc.setTextColor(...NAVY); doc.setFont("times", "bold"); doc.setFontSize(18);
  doc.text(spec.title, M, y); y += 18;
  if (spec.subtitle) {
    doc.setTextColor(...INK6); doc.setFont("helvetica", "normal"); doc.setFontSize(10);
    const lines = doc.splitTextToSize(spec.subtitle, W - 2 * M);
    doc.text(lines, M, y); y += lines.length * 13 + 6;
  }
  if (spec.numbers?.length) {
    const per = Math.min(spec.numbers.length, 4);
    const cw = (W - 2 * M) / per;
    spec.numbers.forEach(([label, value], i) => {
      const col = i % per, row = Math.floor(i / per);
      const x = M + col * cw, yy = y + row * 46;
      doc.setDrawColor(...LINE); if (col) doc.line(x - 8, yy, x - 8, yy + 36);
      doc.setTextColor(...INK6); doc.setFontSize(8.5); doc.text(String(label), x, yy + 10);
      doc.setTextColor(...NAVY); doc.setFont("times", "bold"); doc.setFontSize(16); doc.text(String(value), x, yy + 30);
      doc.setFont("helvetica", "normal");
    });
    y += Math.ceil(spec.numbers.length / per) * 46 + 8;
  }
  (spec.images || []).filter(Boolean).forEach((img) => {
    const w = W - 2 * M, h = w * (img.h || 380) / (img.w || 900);
    if (y + h > 780) { doc.addPage(); y = 50; }
    doc.addImage(img.url || img, "PNG", M, y, w, h, undefined, "FAST"); y += h + 4;
    if (img.caption) { doc.setTextColor(...INK6); doc.setFontSize(8.5); doc.text(doc.splitTextToSize(img.caption, w), M, y + 8); y += 22; }
  });
  if (spec.table?.body?.length) {
    doc.autoTable({
      startY: y + 6, head: [spec.table.head], body: spec.table.body.slice(0, spec.table.max || 18), margin: { left: M, right: M },
      styles: { font: "helvetica", fontSize: 8.5, textColor: INK, lineColor: LINE, lineWidth: 0.5, cellPadding: 4 },
      headStyles: { fillColor: [255, 255, 255], textColor: INK6, fontStyle: "bold", lineWidth: { bottom: 1 } },
      theme: "plain",
      columnStyles: spec.table.numeric ? Object.fromEntries(spec.table.numeric.map((i) => [i, { halign: "right" }])) : {},
    });
    y = doc.lastAutoTable.finalY + 8;
  }
  if (spec.note) {
    doc.setTextColor(...INK6); doc.setFontSize(8.5);
    doc.text(doc.splitTextToSize(spec.note, W - 2 * M), M, Math.min(y + 12, 800));
  }
}

export function finishPdf(doc, filename) {
  const n = doc.getNumberOfPages();
  for (let i = 1; i <= n; i++) {
    doc.setPage(i);
    doc.setTextColor(...INK6); doc.setFontSize(8);
    doc.text(`${i} / ${n}`, doc.internal.pageSize.getWidth() - 40, 820, { align: "right" });
  }
  doc.save(filename);
}
