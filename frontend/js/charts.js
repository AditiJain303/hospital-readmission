// Chart.js defaults and helpers shared by every chart.
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

let ready = false;
function setup() {
  if (ready || !window.Chart) return;
  ready = true;
  const ann = window["chartjs-plugin-annotation"];
  if (ann) window.Chart.register(ann);
  const C = window.Chart.defaults;
  C.font.family = css("--font-ui");
  C.font.size = 12;
  C.color = css("--ink-600");
  C.borderColor = css("--line-soft");
  C.maintainAspectRatio = false;
  C.animation.duration = 250;
  C.plugins.legend.display = false;
  C.plugins.tooltip.backgroundColor = css("--ink-900");
  C.plugins.tooltip.padding = 10;
  C.plugins.tooltip.cornerRadius = 6;
  C.plugins.tooltip.titleFont = { weight: "600" };
  C.elements.bar.borderRadius = 2;
  C.elements.line.borderWidth = 2;
  C.elements.point.radius = 0;
  C.elements.point.hoverRadius = 4;
}

export const colors = () => ({
  navy: css("--navy-900"), navy7: css("--navy-700"), teal: css("--teal-600"), blue: css("--blue-600"),
  mint: css("--teal-100"), muted: css("--series-muted"), line: css("--line"), ink6: css("--ink-600"),
  high: css("--tier-high"), med: css("--tier-med"), low: "#9AA6AE", medBg: css("--tier-med-bg"),
});

export const pctAxis = (max) => ({
  beginAtZero: true, max,
  ticks: { callback: (v) => `${Math.round(v * 100)}%` },
  grid: { color: css("--line-soft") }, border: { display: false },
});
export const catAxis = () => ({ grid: { display: false }, border: { color: css("--line") } });

const charts = new WeakMap();
export function makeChart(canvas, config) {
  setup();
  charts.get(canvas)?.destroy();
  const c = new window.Chart(canvas, config);
  charts.set(canvas, c);
  return c;
}

// Renders a config off-screen and returns a PNG data URL (for PDF export).
export async function chartImage(config, w = 900, h = 380) {
  setup();
  const holder = document.createElement("div");
  holder.style.cssText = `position:fixed;left:-10000px;top:0;width:${w}px;height:${h}px`;
  const canvas = document.createElement("canvas");
  holder.appendChild(canvas);
  document.body.appendChild(holder);
  const cfg = { ...config, options: { ...(config.options || {}), animation: false, responsive: true, devicePixelRatio: 2 } };
  const c = new window.Chart(canvas, cfg);
  const url = c.toBase64Image("image/png", 1);
  c.destroy();
  holder.remove();
  return url;
}

export const canvasImage = (canvas) => canvas ? canvas.toDataURL("image/png", 1) : null;
