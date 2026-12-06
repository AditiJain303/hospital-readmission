import { pct } from "../format.js";

export function tierBadge(tier) {
  const t = String(tier || "").toLowerCase();
  return `<span class="tier tier--${t}">${tier || "–"}</span>`;
}

export function riskCell(p) {
  const w = Math.max(2, Math.min(100, p * 100));
  return `<span class="risk"><span class="risk__num">${pct(p)}</span><span class="risk__bar" aria-hidden="true"><i style="width:${w}%"></i></span></span>`;
}
