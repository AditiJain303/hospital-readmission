"""Turn every failure into a short, user-safe message.

Technical detail (stack traces, SQL, file names) goes to the server log with a
reference code; the browser only ever sees plain language plus that code.
"""
import logging
import uuid

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError, OperationalError

log = logging.getLogger("rri.api")
if not logging.getLogger().handlers:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

GENERIC = "Something went wrong on our side. Please try again in a moment."
DB_DOWN = "The patient database is not reachable right now. Please try again shortly."

# Request fields -> words a coordinator would use
FIELD_LABELS = {
    "age": "Age band", "gender": "Sex", "race": "Race", "admission_type_id": "Admission type",
    "admission_source_id": "Admitted from", "discharge_disposition_id": "Discharged to",
    "time_in_hospital": "Length of stay", "num_lab_procedures": "Lab procedures",
    "num_procedures": "Procedures", "num_medications": "Medications given",
    "number_outpatient": "Prior outpatient visits", "number_emergency": "Prior emergency visits",
    "number_inpatient": "Prior inpatient stays", "number_diagnoses": "Diagnoses recorded",
    "diag_1": "Primary diagnosis", "diag_2": "Secondary diagnosis", "diag_3": "Additional diagnosis",
    "phone_number": "Primary phone", "alternate_phone_number": "Alternate phone",
    "patient_nbr": "Existing patient ID", "discharge_date": "Discharge date",
    "medications": "Diabetes medications", "prediction_id": "Discharge", "action_type": "Action type",
    "assigned_to": "Assigned to", "event_type": "Outcome", "username": "Personnel ID",
    "password": "Password", "capacity": "Capacity", "date": "Date", "status": "Status",
}


def _ref():
    return uuid.uuid4().hex[:8]


def _label(loc):
    parts = [str(p) for p in loc if p not in ("body", "query", "path")]
    if not parts:
        return "Request"
    return FIELD_LABELS.get(parts[0], parts[0].replace("_", " ").capitalize())


def install(app: FastAPI):
    @app.exception_handler(RequestValidationError)
    async def validation(request: Request, exc: RequestValidationError):
        fields = sorted({_label(e.get("loc", ())) for e in exc.errors()})
        log.info("validation error on %s %s: %s", request.method, request.url.path, exc.errors())
        msg = ("Please check these fields: " + ", ".join(fields) + ".") if fields else \
            "Some of the information sent was not valid."
        return JSONResponse(status_code=422, content={"detail": msg})

    @app.exception_handler(OperationalError)
    async def db_down(request: Request, exc: OperationalError):
        ref = _ref()
        log.error("database error [%s] on %s %s", ref, request.method, request.url.path, exc_info=exc)
        return JSONResponse(status_code=503, content={"detail": DB_DOWN, "reference": ref})

    @app.exception_handler(DBAPIError)
    async def db_error(request: Request, exc: DBAPIError):
        ref = _ref()
        log.error("database error [%s] on %s %s", ref, request.method, request.url.path, exc_info=exc)
        return JSONResponse(status_code=500, content={"detail": f"{GENERIC} (Reference {ref})", "reference": ref})

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        if isinstance(exc, HTTPException):   # pragma: no cover - FastAPI handles these first
            raise exc
        ref = _ref()
        log.error("unhandled error [%s] on %s %s", ref, request.method, request.url.path, exc_info=exc)
        return JSONResponse(status_code=500, content={"detail": f"{GENERIC} (Reference {ref})", "reference": ref})
