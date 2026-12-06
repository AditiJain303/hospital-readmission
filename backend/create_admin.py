"""Securely create the initial Administrator account (Milestone A).

Run from the project folder (the one containing backend/ and frontend/):
    python -m backend.create_admin
    python -m backend.create_admin --username admin --full-name "Site Admin"

The password is never taken from the command line (so it can't leak into shell
history). It is read interactively, or from the ADMIN_PASSWORD environment
variable for non-interactive setup. The created account is active + verified.
"""
import argparse
import getpass
import os
import sys

from . import accounts, audit, security
from .accounts import AuthError
from .auth_db import create_all


def _read_password():
    env = os.getenv("ADMIN_PASSWORD")
    if env:
        return env
    if not sys.stdin.isatty():
        print("No TTY and ADMIN_PASSWORD not set; cannot read a password.", file=sys.stderr)
        sys.exit(2)
    while True:
        pw = getpass.getpass("New administrator password: ")
        problem = security.password_problem(pw)
        if problem:
            print(f"  {problem}")
            continue
        if pw != getpass.getpass("Confirm password: "):
            print("  Passwords did not match.")
            continue
        return pw


def main():
    ap = argparse.ArgumentParser(description="Create the first Administrator account.")
    ap.add_argument("--username", default="admin")
    ap.add_argument("--full-name", default="Administrator")
    ap.add_argument("--email", default=None)
    ap.add_argument("--staff-id", default=None)
    args = ap.parse_args()

    create_all()  # make sure auth tables exist

    if accounts.by_username(args.username):
        print(f"An account named '{args.username}' already exists. Nothing to do.")
        sys.exit(1)

    password = _read_password()
    try:
        acct = accounts.create_account(
            username=args.username, full_name=args.full_name, role="Administrator",
            password=password, email=args.email, staff_id=args.staff_id,
            status="active", is_verified=True, created_by=None)
    except AuthError as e:
        print(f"Could not create account: {e.message}", file=sys.stderr)
        sys.exit(1)

    audit.record(audit.ACCOUNT_CREATE,
                 actor={"account_id": acct["account_id"], "username": acct["username"], "role": acct["role"]},
                 target_type="account", target_id=acct["account_id"],
                 detail={"username": acct["username"], "role": "Administrator", "via": "cli_bootstrap"})
    print(f"Created Administrator '{acct['username']}' (account_id={acct['account_id']}), active and verified.")


if __name__ == "__main__":
    main()
