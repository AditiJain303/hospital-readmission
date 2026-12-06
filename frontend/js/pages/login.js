import { api } from "../api.js";
import { setAuth } from "../state.js";
import { icons } from "../components/states.js";
import { brandLockup } from "../components/header.js";

export function renderLogin(el) {
  el.innerHTML = `
    <div class="picker">
      <div class="picker__band">
        <div class="picker__band-inner">
          ${brandLockup()}
          <h1>Sign in to continue.</h1>
          <p>30-day readmission risk for patients with diabetes, scored at discharge.</p>
        </div>
      </div>
      <main class="picker__cards" id="main" tabindex="-1">
        <form class="login-form" novalidate>
          <div class="field">
            <label for="login-username">Username</label>
            <input id="login-username" class="input" type="text" required autofocus>
          </div>
          <div class="field">
            <label for="login-password">Password</label>
            <input id="login-password" class="input" type="password" required>
          </div>
          <div class="field-error" id="login-error" role="alert" aria-live="polite"></div>
          <div><button class="btn btn--primary" type="submit">Sign in</button></div>
        </form>
      </main>
      <p class="picker__note">Your account must be verified by an administrator before you can log in.</p>
    </div>`;

  const form = el.querySelector("form");
  const error = el.querySelector("#login-error");
  const username = el.querySelector("#login-username");
  const password = el.querySelector("#login-password");

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    error.textContent = "";
    const btn = form.querySelector("[type=submit]");
    btn.disabled = true;
    btn.textContent = "Signing in...";
    try {
      const res = await api.login({ username: username.value.trim(), password: password.value });
      setAuth(res.token, res.account);
      // redirect to the workspace for their role
      const role = res.account.role;
      if (role === "Care Coordinator" || role === "Nurse" || role === "Administrator") {
        location.hash = "#/coordinator/worklist";
      } else if (role === "Quality Improvement Analyst") {
        location.hash = "#/analyst/overview";
      } else {
        location.hash = "#/";
      }
    } catch (err) {
      btn.disabled = false;
      btn.textContent = "Sign in";
      error.textContent = err.message || "Login failed. Check your username and password.";
    }
  });

  icons();
}
