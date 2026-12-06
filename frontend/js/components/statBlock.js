import { esc } from "../format.js";

// stats: [{label, value, context, warn}]
export function statStrip(stats) {
  return `<div class="stats">${stats.map((s) => `
    <div class="stat${s.warn ? " stat--warn" : ""}">
      <div class="stat__label">${esc(s.label)}</div>
      <div class="stat__value">${esc(s.value)}</div>
      ${s.context ? `<div class="stat__ctx">${esc(s.context)}</div>` : ""}
    </div>`).join("")}</div>`;
}
