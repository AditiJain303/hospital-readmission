"""Auth / RBAC / audit tables.

These live in their OWN MetaData, separate from backend/db.py, on purpose:
they hold staff accounts, sessions and audit history that must survive any
analytics reload.

The patient registry (name + phone numbers) used to be defined here too; it now
lives on the normalised `patients` table in backend/db.py (one row per patient).

Create / upgrade with:  python -m backend.migrate
"""
from sqlalchemy import (BigInteger, Boolean, Column, DateTime, ForeignKey, Index,
                        Integer, MetaData, String, Table, Text)

from .db import engine

auth_metadata = MetaData()

# Access roles (what a person may do). Job titles live on staff.role.
ROLES = ("Administrator", "Nurse", "Care Coordinator", "Quality Improvement Analyst")
ACCOUNT_STATUSES = ("pending", "active", "suspended", "inactive")

CLINICAL_ROLES = ("Administrator", "Nurse", "Care Coordinator")
# May assign follow-ups to other people. The scope differs per role and is enforced in
# backend/main.py: an Administrator may assign/reassign any follow-up to anyone on the staff list;
# a Care Coordinator may delegate to eligible nurses (DELEGATE_TO_ROLES) and reassign only the
# open follow-ups they created. Nurses can only take follow-ups for themselves.
COORDINATING_ROLES = ("Administrator", "Care Coordinator")
# Account roles (staff_accounts.role, NOT the staff.role job title) a Care Coordinator may
# delegate follow-ups to. The assignee also needs an active, verified account.
DELEGATE_TO_ROLES = ("Nurse",)

# Personnel accounts. staff_id links an account to staff.staff_id (the follow-up
# assignee identity, a.k.a. the Personnel ID). FK added by migrate.py.
staff_accounts = Table(
    "staff_accounts", auth_metadata,
    Column("account_id", Integer, primary_key=True, autoincrement=True),
    Column("staff_id", String(8), unique=True),          # Personnel ID -> staff.staff_id
    Column("username", String(64), nullable=False, unique=True),
    Column("email", String(160), unique=True),
    Column("full_name", String(128)),                    # NULL when linked: the name is staff.name
    Column("role", String(32), nullable=False),          # one of ROLES
    Column("password_hash", String(255), nullable=False),
    Column("status", String(16), nullable=False, default="pending"),  # ACCOUNT_STATUSES
    Column("is_verified", Boolean, nullable=False, default=False),   # "certified" by an admin
    Column("failed_attempts", Integer, nullable=False, default=0),
    Column("locked_until", DateTime),                    # account lockout window end
    Column("last_login_at", DateTime),
    Column("password_changed_at", DateTime),
    Column("created_at", DateTime, nullable=False),
    Column("created_by", Integer),                       # account_id of creator (NULL = CLI bootstrap)
    Column("updated_at", DateTime, nullable=False),
    Index("ix_staff_accounts_status", "status"),
)

# Opaque session tokens. The raw token is never stored; only its SHA-256 hash.
sessions = Table(
    "sessions", auth_metadata,
    Column("session_id", Integer, primary_key=True, autoincrement=True),
    Column("account_id", Integer, ForeignKey("staff_accounts.account_id", ondelete="CASCADE"), nullable=False),
    Column("token_hash", String(64), nullable=False, unique=True),   # sha256 hex
    Column("created_at", DateTime, nullable=False),
    Column("expires_at", DateTime, nullable=False),
    Column("revoked_at", DateTime),                      # set on logout / invalidation
    Column("ip", String(64)),
    Column("user_agent", String(256)),
    Index("ix_sessions_account", "account_id"),
)

# Append-only audit log. No UPDATE/DELETE is ever issued against this table by the app.
audit_log = Table(
    "audit_log", auth_metadata,
    Column("audit_id", BigInteger, primary_key=True, autoincrement=True),
    Column("at", DateTime, nullable=False),
    Column("actor_account_id", Integer),                 # NULL for anonymous / system
    Column("actor_username", String(64)),
    Column("actor_role", String(32)),
    Column("action", String(64), nullable=False),        # e.g. login.success, encounter.delete
    Column("target_type", String(32)),                   # e.g. patient, encounter, account, followup
    Column("target_id", String(64)),
    Column("detail", Text),                              # JSON string, no raw secrets
    Column("ip", String(64)),
    Index("ix_audit_at", "at"),
    Index("ix_audit_action", "action"),
)


def create_all():
    auth_metadata.create_all(engine)


def drop_all():
    """Only for throwaway test databases. Never called by the app or load_db."""
    auth_metadata.drop_all(engine)
