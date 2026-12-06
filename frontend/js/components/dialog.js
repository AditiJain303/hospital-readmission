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

/**
 * Confirmation with one required-or-optional choice (a <select>). Resolves to
 * { ok: true, value } or { ok: false }. `optionsHtml` is pre-escaped <option>/<optgroup> markup.
 */
export function confirmWithChoice({ title, body, label, optionsHtml, hint = "", required = false,
  requiredText = "Choose an option.", confirmLabel = "Confirm", cancelLabel = "Cancel" }) {
  return new Promise((resolve) => {
    const d = document.createElement("dialog");
    d.className = "dialog";
    d.setAttribute("aria-labelledby", "dlgc-title");
    d.innerHTML = `<form method="dialog">
      <div class="dialog__body"><h2 id="dlgc-title">${esc(title)}</h2><p>${esc(body)}</p>
        <div class="field" style="margin-top:12px"><label for="dlgc-choice">${esc(label)}</label>
          <select id="dlgc-choice" class="select" aria-describedby="dlgc-err">${optionsHtml}</select>
          ${hint ? `<span class="small muted">${esc(hint)}</span>` : ""}
          <span class="field-error" id="dlgc-err" aria-live="polite"></span></div>
      </div>
      <div class="dialog__actions">
        <button class="btn" value="cancel">${esc(cancelLabel)}</button>
        <button class="btn btn--primary" value="ok">${esc(confirmLabel)}</button>
      </div></form>`;
    document.body.appendChild(d);
    const opener = document.activeElement;
    const sel = d.querySelector("#dlgc-choice");
    d.querySelector('[value="ok"]').addEventListener("click", (e) => {
      if (required && !sel.value) {
        e.preventDefault();
        d.querySelector("#dlgc-err").textContent = requiredText;
        sel.focus();
      }
    });
    sel.addEventListener("change", () => { d.querySelector("#dlgc-err").textContent = ""; });
    d.addEventListener("close", () => {
      const ok = d.returnValue === "ok";
      resolve(ok ? { ok, value: sel.value } : { ok: false });
      d.remove();
      opener?.focus?.();
    });
    d.showModal();
    sel.focus();
  });
}
