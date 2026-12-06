import { esc } from "../format.js";

/**
 * Destructive-action confirmation with an optional reason. Resolves to
 * { ok: true, reason } or { ok: false }. `points` is a list of plain-language consequences.
 */
export function confirmWithReason({ title, body, points = [], confirmLabel = "Delete", reasonLabel = "Reason (optional)" }) {
  return new Promise((resolve) => {
    const d = document.createElement("dialog");
    d.className = "dialog dialog--danger";
    d.setAttribute("aria-labelledby", "dlgr-title");
    d.innerHTML = `<form method="dialog">
      <div class="dialog__body"><h2 id="dlgr-title">${esc(title)}</h2><p>${esc(body)}</p>
        ${points.length ? `<ul class="dialog__points">${points.map((p) => `<li>${esc(p)}</li>`).join("")}</ul>` : ""}
        <div class="field" style="margin-top:12px"><label for="dlgr-reason">${esc(reasonLabel)}</label>
          <textarea id="dlgr-reason" class="textarea" rows="2" maxlength="500" placeholder="For example: registered twice by mistake"></textarea></div>
      </div>
      <div class="dialog__actions">
        <button class="btn" value="cancel">Cancel</button>
        <button class="btn btn--danger" value="ok">${esc(confirmLabel)}</button>
      </div></form>`;
    document.body.appendChild(d);
    const opener = document.activeElement;
    d.addEventListener("close", () => {
      const ok = d.returnValue === "ok";
      resolve(ok ? { ok, reason: d.querySelector("#dlgr-reason").value.trim() } : { ok: false });
      d.remove();
      opener?.focus?.();
    });
    d.showModal();
    d.querySelector('[value="cancel"]').focus();
  });
}

// Native <dialog>: focus is kept inside and Esc cancels.
export function confirmDialog({ title, body, confirmLabel = "Confirm", cancelLabel = "Cancel" }) {
  return new Promise((resolve) => {
    const d = document.createElement("dialog");
    d.className = "dialog";
    d.setAttribute("aria-labelledby", "dlg-title");
    d.innerHTML = `<form method="dialog">
      <div class="dialog__body"><h2 id="dlg-title">${esc(title)}</h2><p>${esc(body)}</p></div>
      <div class="dialog__actions">
        <button class="btn" value="cancel">${esc(cancelLabel)}</button>
        <button class="btn btn--primary" value="ok">${esc(confirmLabel)}</button>
      </div></form>`;
    document.body.appendChild(d);
    const opener = document.activeElement;
    d.addEventListener("close", () => {
      resolve(d.returnValue === "ok");
      d.remove();
      opener?.focus?.();
    });
    d.showModal();
    d.querySelector('[value="ok"]').focus();
  });
}
