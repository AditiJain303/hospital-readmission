import { api } from "../../api.js";
import { state, todayIso, dataChanged, CLINICAL_ROLES } from "../../state.js";
import { esc, dateLong } from "../../format.js";
import { tierBadge } from "../../components/tierBadge.js";
import { icons, toast, errorState, skeleton } from "../../components/states.js";
import { requireSignIn } from "../../components/signIn.js";

// Shown first because they are by far the most prescribed in the data; all 23 are always sent.
const COMMON_MEDS = ["insulin", "metformin", "glipizide", "glyburide", "pioglitazone", "rosiglitazone",
  "glimepiride", "repaglinide"];
const MED_STATUS_LABEL = { No: "Not prescribed", Steady: "Steady dose", Up: "Dose increased", Down: "Dose decreased" };

export async function render(main) {
  main.innerHTML = `
    <header class="page-head">
      <div class="page-head__text">
        <h1>Add new patient</h1>
        <p>Register a patient and their admission. A 30-day readmission risk score is calculated straight away when every model input is filled in; otherwise the record is saved as <b>incomplete data</b> with no score.</p>
      </div>
    </header>
    <div data-body></div>`;
  const body = main.querySelector("[data-body]");
  if (!requireSignIn(body, state.account, {
    title: "Sign in to register patients",
    intro: "Registering patients is limited to signed-in clinical personnel.",
    allowedRoles: CLINICAL_ROLES,
    deniedText: "Your role can't register patients. This is enforced by the server; ask an administrator if you need it.",
  })) return;
  skeleton(body, 8, 3);
  let ref;
  try { ref = await api.reference(); } catch (err) { errorState(body, err, () => render(main)); return; }
  renderForm(body, ref);
}

const opt = (v, label, sel) => `<option value="${esc(v)}"${sel ? " selected" : ""}>${esc(label)}</option>`;
const select = (id, items, { blank = "Select…", value } = {}) =>
  `<select id="${id}" class="select">${blank != null ? opt("", blank) : ""}${items.map((i) =>
    typeof i === "object" ? opt(i.id ?? i.key, i.label, String(i.id ?? i.key) === String(value)) : opt(i, i, i === value)).join("")}</select>`;
const num = (id, { min = 0, max, value = "" } = {}) =>
  `<input id="${id}" class="input input--num" type="number" inputmode="numeric" min="${min}"${max ? ` max="${max}"` : ""} value="${value}">`;

function renderForm(main, ref) {
  const today = todayIso();
  const meds = [...ref.medications].sort((a, b) => {
    const ia = COMMON_MEDS.indexOf(a.key), ib = COMMON_MEDS.indexOf(b.key);
    return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib);
  });
  const medRow = (m) => `<div class="med-row"><label for="med-${m.key}">${esc(m.label)}</label>
      <select id="med-${m.key}" class="select select--sm" data-med="${m.key}">${ref.medication_statuses.map((s) =>
        opt(s, MED_STATUS_LABEL[s] || s, s === "No")).join("")}</select></div>`;

  main.innerHTML = `
    <div class="panel panel--pad" style="max-width:920px" data-form>
    <form novalidate>
      <section class="pt-section"><h3>Patient</h3>
        <div class="grid-2" style="gap:16px">
          <div class="field"><label for="rg-name">Full name</label><input id="rg-name" class="input" autocomplete="off"></div>
          <div class="field"><label for="rg-existing">Existing patient ID <span class="muted">(leave blank for a new patient)</span></label>
            <input id="rg-existing" class="input" inputmode="numeric"></div>
          <div class="field"><label for="rg-phone">Primary phone <span class="muted">(required for a new patient)</span></label>
            <input id="rg-phone" class="input" placeholder="e.g. 98765 43210 or +1 415 555 0132"></div>
          <div class="field"><label for="rg-alt">Alternate phone <span class="muted">(optional)</span></label><input id="rg-alt" class="input"></div>
          <div class="field"><label for="rg-gender">Sex</label>${select("rg-gender", ref.genders)}</div>
          <div class="field"><label for="rg-race">Race <span class="muted">(optional)</span></label>${select("rg-race", ref.races, { blank: "Not recorded" })}</div>
        </div>
      </section>

      <section class="pt-section"><h3>Admission</h3>
        <div class="grid-2" style="gap:16px">
          <div class="field"><label for="rg-date">Discharge date</label>
            <input id="rg-date" class="input" type="date" max="${today}" value="${today}">
            <span class="small muted">Actual date. Defaults to today; can't be in the future.</span></div>
          <div class="field"><label for="rg-age">Age band</label>${select("rg-age", ref.age_bands)}</div>
          <div class="field"><label for="rg-adm">Admission type</label>${select("rg-adm", ref.admission_type)}</div>
          <div class="field"><label for="rg-src">Admitted from</label>${select("rg-src", ref.admission_source)}</div>
          <div class="field"><label for="rg-dest">Discharged to</label>${select("rg-dest", ref.discharge_disposition)}</div>
          <div class="field"><label for="rg-los">Length of stay (days)</label>${num("rg-los", { min: 1, max: 365 })}</div>
          <div class="field"><label for="rg-spec">Admitting specialty <span class="muted">(optional)</span></label>
            <input id="rg-spec" class="input" list="rg-spec-list" autocomplete="off">
            <datalist id="rg-spec-list">${ref.medical_specialty.map((s) => `<option value="${esc(s)}">`).join("")}</datalist></div>
        </div>
      </section>

      <section class="pt-section"><h3>Clinical details <span class="muted small">(model inputs)</span></h3>
        <div class="grid-3" style="gap:16px">
          <div class="field"><label for="rg-labs">Lab procedures</label>${num("rg-labs")}</div>
          <div class="field"><label for="rg-proc">Procedures</label>${num("rg-proc")}</div>
          <div class="field"><label for="rg-meds">Medications given</label>${num("rg-meds")}</div>
          <div class="field"><label for="rg-diag-n">Diagnoses recorded</label>${num("rg-diag-n", { min: 1 })}</div>
          <div class="field"><label for="rg-diag1">Primary diagnosis (ICD-9)</label><input id="rg-diag1" class="input" placeholder="e.g. 428"></div>
          <div class="field"><label for="rg-diag2">Secondary diagnosis <span class="muted">(optional)</span></label><input id="rg-diag2" class="input" placeholder="e.g. 250.02"></div>
          <div class="field"><label for="rg-diag3">Additional diagnosis <span class="muted">(optional)</span></label><input id="rg-diag3" class="input" placeholder="e.g. 401"></div>
          <div class="field"><label for="rg-inp">Inpatient stays, past year</label>${num("rg-inp", { value: 0 })}</div>
          <div class="field"><label for="rg-erg">Emergency visits, past year</label>${num("rg-erg", { value: 0 })}</div>
          <div class="field"><label for="rg-out">Outpatient visits, past year</label>${num("rg-out", { value: 0 })}</div>
          <div class="field"><label for="rg-a1c">A1C result <span class="muted">(optional)</span></label>${select("rg-a1c", ref.a1c, { blank: "Not measured" })}</div>
          <div class="field"><label for="rg-glu">Max glucose <span class="muted">(optional)</span></label>${select("rg-glu", ref.glucose, { blank: "Not measured" })}</div>
        </div>
      </section>

      <section class="pt-section" aria-describedby="med-help"><h3>Diabetes medications at discharge</h3>
        <p class="small muted" id="med-help">Set each medication the patient takes. Anything left as “Not prescribed” is recorded as not prescribed.
          The model uses how many are prescribed and how many had a dose change.</p>
        <div class="med-grid">${meds.slice(0, COMMON_MEDS.length).map(medRow).join("")}</div>
        <details class="med-more"><summary>Other diabetes medications (${meds.length - COMMON_MEDS.length})</summary>
          <div class="med-grid">${meds.slice(COMMON_MEDS.length).map(medRow).join("")}</div></details>
        <div class="med-summary small" data-med-summary aria-live="polite"></div>
        <div class="field" style="margin-top:12px;max-width:340px"><label for="rg-change">Diabetes medication changed during the stay?</label>
          <select id="rg-change" class="select"><option value="No">No</option><option value="Ch">Yes</option></select></div>
      </section>

      <div class="field-error" id="rg-error" role="alert" aria-live="polite"></div>
      <div style="display:flex;gap:12px;align-items:center"><button class="btn btn--primary" type="submit">Register patient</button>
        <span class="small muted">Registered as ${esc(state.account.full_name)}</span></div>
    </form></div>
    <div hidden data-result style="margin-top:24px"></div>`;

  const form = main.querySelector("form");
  const result = main.querySelector("[data-result]");
  const $ = (s) => form.querySelector(s);
  const val = (s) => $(s).value.trim();
  const int = (s) => (val(s) === "" ? null : Number(val(s)));
  let changeTouched = false;

  function medValues() {
    const out = {};
    form.querySelectorAll("[data-med]").forEach((s) => { out[s.dataset.med] = s.value; });
    return out;
  }
  function updateMedSummary() {
    const v = Object.values(medValues());
    const active = v.filter((x) => x !== "No").length, changed = v.filter((x) => x === "Up" || x === "Down").length;
    main.querySelector("[data-med-summary]").textContent =
      `${active} prescribed · ${changed} with a dose change (these two counts go into the risk model).`;
    if (!changeTouched) $("#rg-change").value = changed ? "Ch" : "No";
  }
  form.querySelectorAll("[data-med]").forEach((s) => s.addEventListener("change", updateMedSummary));
  $("#rg-change").addEventListener("change", () => { changeTouched = true; });
  updateMedSummary();

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const err = $("#rg-error");
    err.textContent = "";
    const existing = val("#rg-existing");
    if (!existing && !val("#rg-phone")) { err.textContent = "Enter a primary phone number for a new patient."; $("#rg-phone").focus(); return; }
    if (val("#rg-date") > todayIso()) { err.textContent = "Discharge date can't be in the future."; $("#rg-date").focus(); return; }
    const body = {
      full_name: val("#rg-name") || null,
      phone_number: val("#rg-phone") || null,
      alternate_phone_number: val("#rg-alt") || null,
      gender: val("#rg-gender") || null,
      race: val("#rg-race") || null,
      discharge_date: val("#rg-date") || null,
      age: val("#rg-age") || null,
      admission_type_id: int("#rg-adm"),
      admission_source_id: int("#rg-src"),
      discharge_disposition_id: int("#rg-dest"),
      time_in_hospital: int("#rg-los"),
      medical_specialty: val("#rg-spec") || null,
      num_lab_procedures: int("#rg-labs"),
      num_procedures: int("#rg-proc"),
      num_medications: int("#rg-meds"),
      number_diagnoses: int("#rg-diag-n"),
      diag_1: val("#rg-diag1") || null,
      diag_2: val("#rg-diag2") || null,
      diag_3: val("#rg-diag3") || null,
      number_inpatient: int("#rg-inp"),
      number_emergency: int("#rg-erg"),
      number_outpatient: int("#rg-out"),
      A1Cresult: val("#rg-a1c") || null,
      max_glu_serum: val("#rg-glu") || null,
      change: val("#rg-change"),
      medications: medValues(),          // all 23, explicitly
    };
    if (existing) body.patient_nbr = Number(existing);
    const btn = form.querySelector("[type=submit]");
    btn.disabled = true; btn.textContent = "Registering…";
    try {
      const res = await api.registerPatient(body);
      renderResult(result, res);
      toast(res.prediction.status === "scored" ? "Patient registered and scored." : "Patient registered (incomplete data).");
      dataChanged("registration");
      form.reset();
      $("#rg-date").value = todayIso();
      changeTouched = false;
      updateMedSummary();
    } catch (ex) {
      err.textContent = ex.message;
    } finally {
      btn.disabled = false; btn.textContent = "Register patient";
    }
  });
  icons();
}

function renderResult(el, res) {
  el.hidden = false;
  const p = res.prediction;
  const scored = p.status === "scored";
  const mi = res.model_inputs;
  el.innerHTML = `
    <div class="panel panel--pad">
      <h3>Registration result</h3>
      <dl class="facts" style="grid-template-columns:repeat(4,1fr)">
        <div><dt>Patient ID</dt><dd class="tabular">${esc(res.patient_nbr)}${res.new_patient ? ' <span class="badge badge--info">New</span>' : ""}</dd></div>
        <div><dt>Encounter ID</dt><dd class="tabular">${esc(res.encounter_id)}</dd></div>
        <div><dt>Discharged</dt><dd>${esc(dateLong(res.discharge_date))}</dd></div>
        <div><dt>Status</dt><dd>${scored ? "Scored" : "Incomplete data"}</dd></div>
      </dl>
      ${scored ? `
        <div class="pt-risk" style="margin-top:16px">
          <div class="pt-risk__num">${(p.probability * 100).toFixed(1)}%</div>
          <div class="pt-risk__label">Estimated 30-day readmission risk</div>
          ${tierBadge(p.risk_tier)}
        </div>
        ${mi ? `<p class="small muted" style="margin-top:8px">Diabetes medications counted by the model: ${mi.n_meds_active} prescribed, ${mi.n_meds_changed} with a dose change.</p>` : ""}
        ${p.reasons?.length ? `<p class="small" style="margin-top:8px"><b>Why:</b> ${p.reasons.map(esc).join(" · ")}</p>` : ""}
        <div style="display:flex;gap:8px;margin-top:16px;flex-wrap:wrap">
          <a class="btn btn--primary" href="#/coordinator/worklist" data-open-wl><i data-lucide="list-ordered"></i>Show in General worklist</a>
          <a class="btn" href="#/coordinator/patient/${esc(res.encounter_id)}"><i data-lucide="external-link"></i>Open patient</a>
        </div>` : `
        <p class="muted" style="margin-top:12px">Saved with <b>incomplete data</b>, so it is not on the worklist yet. Missing: ${p.missing_fields.map(esc).join(", ")}. No risk score was made up.</p>`}
    </div>`;
  el.querySelector("[data-open-wl]")?.addEventListener("click", () => { state.worklistDate = res.discharge_date; });
  el.scrollIntoView({ behavior: "smooth", block: "start" });
  icons();
}
