import { esc } from "../format.js";
import { state, clearAuth } from "../state.js";
import { api } from "../api.js";
import { signIn } from "./signIn.js";
import { icons, toast } from "./states.js";

export const ROLES = {
  coordinator: { name: "Care Coordinator", icon: "clipboard-list", home: "#/coordinator/worklist" },
  analyst: { name: "Quality Improvement Analyst", icon: "chart-line", home: "#/analyst/overview" },
};

// Brand lockup (presentation only): mark | VITA HOSPITALS / Care Bridge / Life comes first.
export function brandLockup(link = false) {
  const tag = link ? "a" : "div";
  return `<${tag} class="brand"${link ? ' href="#/" aria-label="Vita Hospitals Care Bridge, choose workspace"' : ""}>
      <img class="brand__mark" src="assets/logo-mark.png" alt="" width="46" height="46">
      <span class="brand__rule" aria-hidden="true"></span>
      <span class="brand__text"${link ? ' aria-hidden="true"' : ""}>
        <span class="brand__parent"><b>Vita</b> Hospitals</span>
        <span class="brand__name">Care Bridge</span>
        <span class="brand__tagline">Life comes first.</span>
      </span>
    </${tag}>`;
}

export function renderHeader(el, role) {
  const acct = state.account;
  const isAdmin = acct?.role === "Administrator";
  // Each signed-in role has one section, so there is no workspace switch (analysts may still
  // look at the read-only worklist, like a guest).
  const analyst = acct?.role === "Quality Improvement Analyst";

  const authArea = acct
    ? `<div class="role-menu">
        <button class="pill role-pill" type="button" aria-haspopup="menu" aria-expanded="false">
          <i data-lucide="user"></i>${esc(acct.full_name || acct.username)}<i data-lucide="chevron-down"></i>
        </button>
        <div class="menu" role="menu" hidden>
          <div class="menu__label">${esc(acct.role)} · Personnel ID ${esc(acct.personnel_id || acct.staff_id || acct.username)}</div>
          ${isAdmin ? `<a role="menuitem" href="#/coordinator/admin-staff"><i data-lucide="users"></i>Personnel &amp; roles</a>
          <a role="menuitem" href="#/coordinator/admin-deleted"><i data-lucide="archive-restore"></i>Deleted records</a>
          <a role="menuitem" href="#/coordinator/admin-audit"><i data-lucide="file-text"></i>Audit log</a><hr>` : ""}
          ${analyst ? `<a role="menuitem" href="${ROLES.coordinator.home}"><i data-lucide="clipboard-list"></i>General worklist (read-only)</a><hr>` : ""}
          <a role="menuitem" href="#" data-password><i data-lucide="key-round"></i>Change password</a>
          <a role="menuitem" href="#" data-logout><i data-lucide="log-out"></i>Sign out</a>
        </div>
      </div>`
    : `<span class="header-auth">
        <a href="#/" class="btn btn--sm" title="Switch between Care Coordinator and Analyst views">
          <i data-lucide="repeat"></i> Switch views
        </a>
        <button class="btn btn--sm" type="button" data-signin><i data-lucide="log-in"></i> Personnel sign in</button>
      </span>`;

  el.innerHTML = `
    <header class="app-header">
      <div class="app-header__inner">
        ${brandLockup(true)}
        <span class="app-header__spacer"></span>
        ${authArea}
      </div>
    </header>`;

  if (!acct) {
    el.querySelector("[data-signin]")?.addEventListener("click", () => openSignInModal(el));
    return;
  }
  const btn = el.querySelector(".role-pill");
  const menu = el.querySelector(".menu");
  const setOpen = (open) => {
    menu.hidden = !open;
    btn.setAttribute("aria-expanded", String(open));
    if (open) menu.querySelector("a")?.focus();
  };
  btn.addEventListener("click", () => setOpen(menu.hidden));
  menu.addEventListener("keydown", (e) => {
    const items = [...menu.querySelectorAll("a")];
    const i = items.indexOf(document.activeElement);
    if (e.key === "Escape") { setOpen(false); btn.focus(); }
    if (e.key === "ArrowDown") { e.preventDefault(); items[(i + 1) % items.length].focus(); }
    if (e.key === "ArrowUp") { e.preventDefault(); items[(i - 1 + items.length) % items.length].focus(); }
  });
  document.addEventListener("click", (e) => { if (!el.contains(e.target)) setOpen(false); });
  menu.querySelector("[data-logout]").addEventListener("click", async (e) => {
    e.preventDefault();
    setOpen(false);
    try { await api.logout(); } catch { /* the session is dropped locally either way */ }
    clearAuth();                // the router re-renders the page as a guest
    toast("Signed out.");
  });
  menu.querySelector("[data-password]").addEventListener("click", (e) => {
    e.preventDefault();
    setOpen(false);
    openPasswordDialog();
  });
}

/** Header sign-in (same login as the embedded forms). */
export function openSignInModal(_container, onSuccess) {
  const dlg = document.createElement("dialog");
  dlg.className = "dialog auth-modal";
  dlg.setAttribute("aria-labelledby", "hdr-si-h");
  dlg.innerHTML = `
    <form class="dialog__body" novalidate>
      <h2 id="hdr-si-h">Personnel sign in</h2>
      <p>Enter your Personnel ID and password.</p>
      <div class="field" style="margin-top:16px"><label for="hdr-user">Personnel ID</label>
        <input id="hdr-user" class="input" type="text" required autocomplete="username" autocapitalize="none" placeholder="e.g. s01"></div>
      <div class="field" style="margin-top:12px"><label for="hdr-pass">Password</label>
        <input id="hdr-pass" class="input" type="password" required autocomplete="current-password"></div>
      <div class="field-error" data-err role="alert" aria-live="polite" style="margin-top:8px"></div>
      <div class="dialog__actions" style="margin-top:16px;border-top:none;padding:0">
        <button type="button" class="btn" data-cancel>Cancel</button>
        <button type="submit" class="btn btn--primary">Sign in</button>
      </div>
    </form>`;
  document.body.appendChild(dlg);
  dlg.showModal();
  const errEl = dlg.querySelector("[data-err]");
  dlg.querySelector("[data-cancel]").addEventListener("click", () => dlg.close());
  dlg.addEventListener("close", () => dlg.remove());
  dlg.querySelector("form").addEventListener("submit", async (e) => {
    e.preventDefault();
    errEl.textContent = "";
    const u = dlg.querySelector("#hdr-user").value, p = dlg.querySelector("#hdr-pass").value;
    if (!u.trim() || !p) { errEl.textContent = "Enter your Personnel ID and password."; return; }
    const b = dlg.querySelector("[type=submit]");
    b.disabled = true; b.textContent = "Signing in…";
    try {
      const account = await signIn(u, p);
      dlg.close();
      onSuccess?.(account);
    } catch (err) {
      b.disabled = false; b.textContent = "Sign in";
      errEl.textContent = err.message;
    }
  });
}

function openPasswordDialog() {
  const dlg = document.createElement("dialog");
  dlg.className = "dialog";
  dlg.setAttribute("aria-labelledby", "pw-h");
  dlg.innerHTML = `
    <form class="dialog__body" novalidate>
      <h2 id="pw-h">Change your password</h2>
      <p>At least 10 characters, with a letter and a digit. Other devices are signed out.</p>
      <div class="field" style="margin-top:12px"><label for="pw-cur">Current password</label>
        <input id="pw-cur" class="input" type="password" autocomplete="current-password"></div>
      <div class="field" style="margin-top:12px"><label for="pw-new">New password</label>
        <input id="pw-new" class="input" type="password" autocomplete="new-password"></div>
      <div class="field" style="margin-top:12px"><label for="pw-new2">Repeat new password</label>
        <input id="pw-new2" class="input" type="password" autocomplete="new-password"></div>
      <div class="field-error" data-err role="alert" aria-live="polite" style="margin-top:8px"></div>
      <div class="dialog__actions" style="margin-top:16px;border-top:none;padding:0">
        <button type="button" class="btn" data-cancel>Cancel</button>
        <button type="submit" class="btn btn--primary">Change password</button>
      </div>
    </form>`;
  document.body.appendChild(dlg);
  dlg.showModal();
  icons();
  const $ = (s) => dlg.querySelector(s);
  $("[data-cancel]").addEventListener("click", () => dlg.close());
  dlg.addEventListener("close", () => dlg.remove());
  $("form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const err = $("[data-err]");
    err.textContent = "";
    if ($("#pw-new").value !== $("#pw-new2").value) { err.textContent = "The new passwords don't match."; return; }
    try {
      await api.changePassword({ current_password: $("#pw-cur").value, new_password: $("#pw-new").value });
      dlg.close();
      toast("Password changed.");
    } catch (ex) { err.textContent = ex.message; }
  });
}
