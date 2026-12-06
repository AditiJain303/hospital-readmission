import { route } from "./router.js";
import { api } from "./api.js";
import { validateSession, loadCalendar } from "./state.js";

window.addEventListener("hashchange", route);
// Check the stored session (drops expired/revoked tokens) and fetch the server's
// actual date before the first render. Neither blocks the app if the API is down.
Promise.allSettled([validateSession(api), loadCalendar(api)]).finally(route);
