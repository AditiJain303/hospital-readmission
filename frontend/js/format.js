const nf = new Intl.NumberFormat("en-GB");

export const num = (n) => (n == null || Number.isNaN(n) ? "–" : nf.format(Math.round(n)));
export const pct = (x, dp = 1) => (x == null || Number.isNaN(x) ? "–" : `${(x * 100).toFixed(dp)}%`);
export const pts = (x) => `${x >= 0 ? "+" : "−"}${Math.abs(x * 100).toFixed(1)} pts`;

export function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

const toDate = (iso) => (iso instanceof Date ? iso : new Date(iso.length === 10 ? `${iso}T00:00:00` : iso));
export const dateLong = (iso) => toDate(iso).toLocaleDateString("en-GB", { weekday: "long", day: "numeric", month: "long", year: "numeric" });
export const dateShort = (iso) => toDate(iso).toLocaleDateString("en-GB", { day: "numeric", month: "short" });
export const dateMed = (iso) => toDate(iso).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
export const dateTime = (iso) => {
  const d = toDate(iso);
  return `${d.toLocaleDateString("en-GB", { day: "numeric", month: "short" })}, ${d.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })}`;
};
export const isoDay = (d) => {
  const x = toDate(d);
  return `${x.getFullYear()}-${String(x.getMonth() + 1).padStart(2, "0")}-${String(x.getDate()).padStart(2, "0")}`;
};
export const addDays = (iso, n) => { const d = toDate(iso); d.setDate(d.getDate() + n); return isoDay(d); };

export const ageLabel = (band) => (band ? band.replace("[", "").replace(")", "") : "–");
export const sexLabel = (s) => (s === "Female" ? "Female" : s === "Male" ? "Male" : "Not recorded");
