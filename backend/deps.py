"""FastAPI dependencies: current user + role-based access control.

A valid bearer token (Authorization: Bearer <token>) resolves to an active,
verified ("certified") account. RBAC is enforced here, in the backend; the
frontend only mirrors it for display.
"""
from typing import Optional

from fastapi import Depends, Header, HTTPException, Request

from . import accounts
from .auth_db import CLINICAL_ROLES, COORDINATING_ROLES, ROLES


def client_ip(request: Request) -> Optional[str]:
    if request.client:
        return request.client.host
    return None


def token_from_header(authorization: Optional[str]) -> Optional[str]:
    if not authorization:
        return None
    parts = authorization.split(None, 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip()
    return None


def current_account(authorization: Optional[str] = Header(default=None)):
    """Require a valid session. Raises 401 otherwise."""
    acct = accounts.resolve_session(token_from_header(authorization))
    if not acct:
        raise HTTPException(401, "Please sign in with your Personnel ID and password.")
    return acct


def optional_account(authorization: Optional[str] = Header(default=None)):
    """Return the account if a valid token is present, else None (no error)."""
    return accounts.resolve_session(token_from_header(authorization))


def require_roles(*allowed):
    """Dependency factory: allow only the given roles."""
    unknown = set(allowed) - set(ROLES)
    assert not unknown, f"require_roles got unknown roles: {unknown}"

    def checker(acct=Depends(current_account)):
        if acct["role"] not in allowed:
            raise HTTPException(403, "Your role does not have permission to do this.")
        return acct
    return checker


def is_admin(acct) -> bool:
    return bool(acct) and acct["role"] == "Administrator"


def is_coordinating(acct) -> bool:
    """May assign follow-ups to other people (Administrator or Care Coordinator). What each role
    may assign, to whom, and which follow-ups it may reassign is checked per endpoint in main.py."""
    return bool(acct) and acct["role"] in COORDINATING_ROLES


def is_care_coordinator(acct) -> bool:
    return bool(acct) and acct["role"] == "Care Coordinator"


# Convenience dependencies for common gates.
require_admin = require_roles("Administrator")
# Clinical staff + admin: worklist, registration, follow-ups.
require_clinical = require_roles(*CLINICAL_ROLES)
# Quality Improvement Analysis section: analysts only (not admin, nurse or coordinator).
require_analyst = require_roles("Quality Improvement Analyst")
# Roles that may see full (unmasked) phone numbers.
require_phone_access = require_roles(*CLINICAL_ROLES)
