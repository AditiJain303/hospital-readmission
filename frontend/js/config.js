// Switch to the live API by setting USE_MOCKS = false and pointing API_BASE at it.
export const USE_MOCKS = false;   // true = sample data in /mock, no backend needed
export const API_BASE = "http://127.0.0.1:8000";

// Mock mode only
export const MOCK_BASE = "mock/";
export const MOCK_LATENCY_MS = 220;
// Simulated "today": the dataset has no real dates.
export const SIM_TODAY = "2026-11-27";
export const SIM_NOW = "2026-11-27T12:00:00";

export const SUGGESTED_ACTIONS = {
  High: "Nurse call within 48 h + pharmacist medication review",
  Medium: "SMS reminder + warning-signs leaflet",
  Low: "Standard discharge instructions",
};
export const ACTION_TYPES = [
  SUGGESTED_ACTIONS.High,
  SUGGESTED_ACTIONS.Medium,
  SUGGESTED_ACTIONS.Low,
  "Clinic appointment within 7 days",
  "Pharmacist medication review only",
  "Community nurse home visit",
];
export const DUE_HOURS = { High: 48, Medium: 72, Low: 168 };
export const OUTCOME_EVENTS = ["Attempted", "Reached", "Appointment booked", "Escalated to doctor", "Closed"];
export const DIAG_GROUPS = ["Circulatory", "Respiratory", "Digestive", "Diabetes", "Injury",
  "Musculoskeletal", "Genitourinary", "Neoplasms", "Other"];
export const DEFAULT_CAPACITY = 30;
