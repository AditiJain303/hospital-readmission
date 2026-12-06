import { esc } from "../format.js";

export function icons() {
  if (window.lucide) window.lucide.createIcons({ attrs: { "stroke-width": 1.5, "aria-hidden": "true" } });
}

export function skeleton(el, rows = 8, cols = 6) {
  const widths = [40, 90, 60, 70, 120, 80, 100, 60];
  el.innerHTML = `<div class="skeleton" aria-busy="true" aria-label="Loading">${Array.from({ length: rows }, () =>
    `<div class="skeleton__row">${Array.from({ length: cols }, (_, i) => `<i style="width:${widths[i % widths.length]}px"></i>`).join("")}</div>`).join("")}</div>`;
}

export function emptyState(el, title, text = "") {
  el.innerHTML = `<div class="state"><h3>${esc(title)}</h3>${text ? `<p>${esc(text)}</p>` : ""}</div>`;
}

export function errorState(el, err, retry) {
  const unreachable = err && [0, 502, 503, 504].includes(err.status);
  // err.message is already plain language (api.js); technical detail stays in the console.
  el.innerHTML = `<div class="state state--error" role="alert">
    <h3>${unreachable ? "The risk service isn't responding." : "This section could not be loaded."}</h3>
    <p>${esc(err?.message || "Something went wrong. Please try again.")}</p>
    ${retry ? `<button class="btn" type="button" data-retry><i data-lucide="refresh-cw"></i>Retry</button>` : ""}
  </div>`;
  el.querySelector("[data-retry]")?.addEventListener("click", retry);
  icons();
}

export function toast(message) {
  const region = document.getElementById("toasts");
  const t = document.createElement("div");
  t.className = "toast";
  t.textContent = message;
  region.appendChild(t);
  setTimeout(() => t.remove(), 3600);
}

// Runs loader, showing skeleton/error in `el`. Returns data or null.
export async function withStates(el, loader, { rows = 6, cols = 5, onRetry } = {}) {
  skeleton(el, rows, cols);
  try {
    return await loader();
  } catch (err) {
    console.error(err);
    errorState(el, err, onRetry);
    return null;
  }
}
