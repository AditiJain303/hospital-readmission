"""Settings read from backend/.env (or, if that is missing, mysql_connect/.env)."""
import os
from pathlib import Path

from dotenv import load_dotenv

BACKEND = Path(__file__).resolve().parent
ROOT = BACKEND.parent
for env in (BACKEND / ".env", ROOT / "mysql_connect" / ".env"):
    if env.exists():
        load_dotenv(env)
        break

DB_URL = os.getenv("DB_URL", "mysql+pymysql://root:password@localhost:3306/readmission")
CORS_ORIGINS = [o.strip() for o in os.getenv(
    "CORS_ORIGINS",
    "http://127.0.0.1:5173,http://localhost:5173,http://127.0.0.1:3000,http://localhost:3000,"
    "http://127.0.0.1:5500,http://localhost:5500",
).split(",") if o.strip()]

# Must match frontend/js/config.js
SUGGESTED_ACTIONS = {
    "High": "Nurse call within 48 h + pharmacist medication review",
    "Medium": "SMS reminder + warning-signs leaflet",
    "Low": "Standard discharge instructions",
}
DUE_HOURS = {"High": 48, "Medium": 72, "Low": 168}
OUTCOME_EVENTS = ["Attempted", "Reached", "Appointment booked", "Escalated to doctor", "Closed"]
CONTACT_EVENTS = {"Reached", "Appointment booked"}   # counts as "contacted" on Overview
