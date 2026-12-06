/**
 * Authenticated API wrapper (Milestone C).
 *
 * Automatically injects state.token into every call and handles 401 redirects.
 * Pages import this instead of raw `api` so they don't manually pass tokens.
 */
import { api as rawApi } from "./api.js";
import { state, clearAuth } from "./state.js";

function wrapMethod(fn, argCount) {
  return async function(...args) {
    try {
      // Insert state.token as the last argument
      const withToken = [...args.slice(0, argCount), state.token];
      return await fn(...withToken);
    } catch (err) {
      if (err.status === 401) {
        clearAuth();
        location.hash = "#/login";
      }
      throw err;
    }
  };
}

// Export a proxied API that auto-injects token and handles 401. The argCount
// is how many args each method takes BEFORE the token param.
export const api = {
  login: rawApi.login,  // no token for login
  logout: () => rawApi.logout(state.token),
  me: () => rawApi.me(state.token),
  worklist: wrapMethod(rawApi.worklist, 1),
  encounter: wrapMethod(rawApi.encounter, 1),
  patient: wrapMethod(rawApi.patient, 1),
  createFollowup: wrapMethod(rawApi.createFollowup, 1),
  updateFollowup: wrapMethod(rawApi.updateFollowup, 2),
  addEvent: wrapMethod(rawApi.addEvent, 2),
  followups: wrapMethod(rawApi.followups, 1),
  overview: wrapMethod(rawApi.overview, 1),
  missed: wrapMethod(rawApi.missed, 1),
  subgroups: wrapMethod(rawApi.subgroups, 1),
  diagnosisCombos: wrapMethod(rawApi.diagnosisCombos, 1),
  cohorts: wrapMethod(rawApi.cohorts, 1),
  profiles: wrapMethod(rawApi.profiles, 0),
  factors: wrapMethod(rawApi.factors, 0),
  modelInfo: wrapMethod(rawApi.modelInfo, 0),
  staff: wrapMethod(rawApi.staff, 0),
  registerPatient: wrapMethod(rawApi.registerPatient, 1),
  patientContact: wrapMethod(rawApi.patientContact, 2),
  updateContact: wrapMethod(rawApi.updateContact, 2),
  adminAccounts: wrapMethod(rawApi.adminAccounts, 0),
  adminCreateAccount: wrapMethod(rawApi.adminCreateAccount, 1),
  adminUpdateAccount: wrapMethod(rawApi.adminUpdateAccount, 2),
  adminAudit: wrapMethod(rawApi.adminAudit, 1),
};
