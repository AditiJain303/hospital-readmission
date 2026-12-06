"""One place for "what time is it" so dates stay consistent across the app.

Two timelines exist and must never be mixed:

* ACTUAL time - the server's local clock. Used for everything that happens in the
  app: registrations, discharge dates of registered patients, follow-up created/due
  times, the worklist's "today". Stored as local 'YYYY-MM-DD' / 'YYYY-MM-DDTHH:MM:SS'
  strings, the same format as the existing follow-up columns.
* SIMULATED time - analysis_runs.sim_today. The historical dataset has no real dates,
  so its held-out encounters were spread over simulated discharge days ending on
  sim_today. Only dataset rows (encounters.split <> 'new') use it.

Security/audit DATETIME columns (sessions, audit_log, created_at on accounts) are UTC,
see security.now().
"""
import re
from datetime import date, datetime, timedelta

OUTCOME_WINDOW_DAYS = 30
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def now_local() -> datetime:
    return datetime.now().replace(microsecond=0)


def today() -> date:
    return now_local().date()


def today_iso() -> str:
    return today().isoformat()


def now_iso() -> str:
    return now_local().strftime("%Y-%m-%dT%H:%M:%S")


def add_hours(iso: str, h: float) -> str:
    return (datetime.fromisoformat(iso) + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:00")


def parse_day(s) -> date | None:
    """'YYYY-MM-DD' -> date, or None if it is not a real calendar date."""
    if not isinstance(s, str) or not _DATE.match(s):
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def outcome_window_closed(discharge_day: str) -> bool:
    """True once the 30-day observation period after an ACTUAL discharge has ended."""
    d = parse_day(discharge_day)
    return d is not None and d + timedelta(days=OUTCOME_WINDOW_DAYS) <= today()
