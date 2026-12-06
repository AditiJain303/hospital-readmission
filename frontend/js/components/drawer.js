import { icons } from "./states.js";

const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
let current = null;

/**
 * Opens a right-side drawer. `render(bodyEl)` fills it.
 * Returns { close, body }. Traps focus, closes on Esc and backdrop click.
 */
export function openDrawer({ label, fullPageHref, render, onClose }) {
  closeDrawer();
  const opener = document.activeElement;
  const backdrop = document.createElement("div");
  backdrop.className = "drawer-backdrop";
  const el = document.createElement("aside");
  el.className = "drawer";
  el.setAttribute("role", "dialog");
  el.setAttribute("aria-modal", "true");
  el.setAttribute("aria-label", label);
  el.innerHTML = `
    <div class="drawer__bar">
      <span class="drawer__title">${label}</span><span class="spacer"></span>
      ${fullPageHref ? `<a class="btn btn--quiet btn--sm" href="${fullPageHref}"><i data-lucide="external-link"></i>Open as page</a>` : ""}
      <button class="btn btn--quiet btn--sm" type="button" data-close aria-label="Close panel"><i data-lucide="x"></i></button>
    </div>
    <div class="drawer__body" tabindex="-1"></div>`;
  document.body.append(backdrop, el);
  document.body.style.overflow = "hidden";

  const body = el.querySelector(".drawer__body");
  const onKey = (e) => {
    if (e.key === "Escape") { e.preventDefault(); close(); }
    if (e.key === "Tab") {
      const f = [...el.querySelectorAll(FOCUSABLE)].filter((n) => n.offsetParent !== null);
      if (!f.length) return;
      const first = f[0], last = f[f.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    }
  };
  function close() {
    if (current !== api) return;
    current = null;
    document.removeEventListener("keydown", onKey, true);
    backdrop.remove(); el.remove();
    document.body.style.overflow = "";
    onClose?.();
    if (opener && document.contains(opener)) opener.focus();
  }
  document.addEventListener("keydown", onKey, true);
  backdrop.addEventListener("click", close);
  el.querySelector("[data-close]").addEventListener("click", close);
  el.querySelector('a[href]')?.addEventListener("click", () => close());

  const api = { close, body, el };
  current = api;
  icons();
  render(body);
  body.focus();
  return api;
}

export function closeDrawer() { current?.close(); }
