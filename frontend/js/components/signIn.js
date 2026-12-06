// Embedded Personnel ID + password form. Rendered inside a page (My follow-ups,
// worklist, ...) in place of the protected content. There is no separate login page.
import { api } from "../api.js";
import { setAuth } from "../state.js";
import { esc } from "../format.js";
import { icons } from "./states.js";

let seq = 0;

export async function signIn(personnelId, password) {
  const res = await api.login({ personnel_id: personnelId.trim(), password });
  setAuth(res.token, res.account);
  return res.account;
}

/**
 * Fill `el` with an inline sign-in form.
 * opts: { title, intro, onSuccess(account), allowedRoles?: string[], deniedText?: string }
 */
export function renderSignInPanel(el, { title = "Sign in", intro = "", onSuccess, allowedRoles, deniedText } = {}) {
  const id = `si${++seq}`;
  el.innerHTML = `
    <section class="signin-panel panel panel--pad" aria-labelledby="${id}-h">
      <h2 id="${id}-h"><i data-lucide="shield-check"></i>${esc(title)}</h2>
      ${intro ? `<p class="muted">${esc(intro)}</p>` : ""}
      <form novalidate>
        <div class="field"><label for="${id}-u">Personnel ID</label>
          <input id="${id}-u" class="input" autocomplete="username" autocapitalize="none" spellcheck="false"
            placeholder="e.g. s01" required></div>
        <div class="field"><label for="${id}-p">Password</label>
          <input id="${id}-p" class="input" type="password" autocomplete="current-password" required></div>
        <div class="field-error" data-err role="alert" aria-live="polite"></div>
        <button class="btn btn--primary" type="submit"><i data-lucide="log-in"></i>Sign in</button>
        <p class="small muted">For authorised hospital personnel only. Forgotten your password? Ask an administrator to reset it.</p>
      </form>
    </section>`;
  icons();
  const form = el.querySelector("form");
  const err = form.querySelector("[data-err]");
  const user = form.querySelector(`#${id}-u`);
  const pass = form.querySelector(`#${id}-p`);
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    err.textContent = "";
    if (!user.value.trim() || !pass.value) {
      err.textContent = "Enter your Personnel ID and password.";
      (user.value.trim() ? pass : user).focus();
      return;
    }
    const btn = form.querySelector("[type=submit]");
    btn.disabled = true;
    btn.lastChild.textContent = "Signing in…";
    try {
      const account = await signIn(user.value, pass.value);
      if (allowedRoles && !allowedRoles.includes(account.role)) {
        err.textContent = deniedText || `Signed in as ${account.role}, which can't open this page.`;
        btn.disabled = false; btn.lastChild.textContent = "Sign in";
        return;
      }
      onSuccess?.(account);
    } catch (ex) {
      err.textContent = ex.message;
      pass.value = "";
      pass.focus();
      btn.disabled = false; btn.lastChild.textContent = "Sign in";
    }
  });
  setTimeout(() => user.focus({ preventScroll: true }), 0);
}

/** For pages that need a signed-in user: returns true when the page may render. */
export function requireSignIn(el, account, { title, intro, allowedRoles, deniedText, onSuccess }) {
  if (account && (!allowedRoles || allowedRoles.includes(account.role))) return true;
  if (account) {
    el.innerHTML = `<div class="state"><h3>Not available for your role</h3><p>${esc(deniedText ||
      `${account.role} accounts can't open this page.`)}</p></div>`;
    return false;
  }
  renderSignInPanel(el, { title, intro, allowedRoles, deniedText, onSuccess });
  return false;
}
