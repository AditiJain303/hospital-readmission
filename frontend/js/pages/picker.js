import { setRole } from "../state.js";
import { ROLES, brandLockup } from "../components/header.js";

const CARDS = [
  { role: "coordinator", text: "Prioritise today's discharges, assign follow-up and log outcomes." },
  { role: "analyst", text: "Find readmission patterns, review missed cases and compare patient groups." },
];

export function renderPicker(el) {
  el.innerHTML = `
    <div class="picker">
      <div class="picker__band">
        <div class="picker__band-inner">
          ${brandLockup()}
          <h1>Choose your workspace.</h1>
          <p>30-day readmission risk for patients with diabetes, scored at discharge.</p>
        </div>
      </div>
      <main class="picker__cards" id="main" tabindex="-1">
        ${CARDS.map((c) => `
          <a class="role-card" href="${ROLES[c.role].home}" data-role="${c.role}">
            <span class="role-card__icon" aria-hidden="true"><i data-lucide="${ROLES[c.role].icon}"></i></span>
            <h2>${ROLES[c.role].name}</h2>
            <p>${c.text}</p>
            <span class="role-card__go">Continue<i data-lucide="arrow-right"></i></span>
          </a>`).join("")}
      </main>
      <p class="picker__note">No sign-in is needed. Your choice is remembered on this device, and you can switch at any time from the header.</p>
    </div>`;
  el.querySelectorAll("[data-role]").forEach((a) => a.addEventListener("click", () => setRole(a.dataset.role)));
}
