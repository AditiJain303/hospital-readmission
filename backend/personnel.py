"""Create and manage personnel sign-in accounts from the command line.

Run from the project folder (the one containing backend/ and frontend/):

  python -m backend.personnel list
      Personnel IDs, roles, status and follow-up assignments (never passwords or hashes).

  python -m backend.personnel bootstrap --out C:\\secure\\initial_credentials.txt
      One-time setup. Creates a sign-in account for every staff member (Personnel ID =
      staff id, e.g. s01) that has none, plus an `admin` Administrator and an `analyst`
      Quality Improvement Analyst. Each gets a random temporary password, written ONCE to
      --out (or printed if --out is omitted). Only Argon2id hashes are stored in MySQL.
      Ask everyone to change their password after first sign-in (header menu).

  python -m backend.personnel create --username jdoe --full-name "J. Doe" --role Nurse --staff-id s07
      Prompts for the password (or set PERSONNEL_PASSWORD for scripted setup).

  python -m backend.personnel reset-password s01          # prompts for the new password
  python -m backend.personnel reset-password s01 --generate
      Sets a new password and signs that person out everywhere.

Admins can also create accounts and reset passwords in the app (Staff page).
"""
import argparse
import getpass
import os
import secrets
import string
import sys
from pathlib import Path

from sqlalchemy import text

from . import accounts, audit, security
from .accounts import AuthError
from .auth_db import ROLES
from .db import engine

JOB_TO_ROLE = {"nurse coordinator": "Care Coordinator", "care coordinator": "Care Coordinator"}
CLI_ACTOR = {"account_id": None, "username": "cli", "role": "system"}


def generate_password(n=14):
    alphabet = string.ascii_letters + string.digits
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(n))
        if security.password_problem(pw) is None and any(c.isupper() for c in pw):
            return pw


def _prompt_password():
    env = os.getenv("PERSONNEL_PASSWORD")
    if env:
        return env
    if not sys.stdin.isatty():
        raise SystemExit("No terminal to prompt on; set PERSONNEL_PASSWORD or use --generate.")
    while True:
        pw = getpass.getpass("New password: ")
        problem = security.password_problem(pw)
        if problem:
            print(f"  {problem}")
            continue
        if pw != getpass.getpass("Confirm password: "):
            print("  Passwords did not match.")
            continue
        return pw


def cmd_list(_a):
    rows = accounts.list_personnel()
    print(f"{'Personnel ID':14} {'Username':12} {'Role':28} {'Status':10} {'Cert.':5} {'Open':>4} {'Done':>4}  Name")
    for r in rows:
        print(f"{(r['staff_id'] or '-'):14} {r['username']:12} {r['role']:28} {r['status']:10} "
              f"{'yes' if r['is_verified'] else 'no':5} {int(r['followups_open'] or 0):>4} "
              f"{int(r['followups_done'] or 0):>4}  {r['full_name']}")
    for s in accounts.unlinked_staff():
        print(f"{s['staff_id']:14} {'(no account)':12} {s['role'] or '-':28}")


def _create(username, full_name, role, password, staff_id=None):
    acct = accounts.create_account(username=username, full_name=full_name, role=role, password=password,
                                   staff_id=staff_id, status="active", is_verified=True, created_by=None)
    audit.record(audit.ACCOUNT_CREATE, actor=CLI_ACTOR, target_type="account", target_id=acct["account_id"],
                 detail={"username": username, "role": role, "staff_id": staff_id, "via": "cli"})
    return acct


def cmd_bootstrap(a):
    made = []
    with engine.connect() as c:
        staff = [dict(r) for r in c.execute(text(
            "SELECT s.staff_id, s.name, s.role FROM staff s LEFT JOIN staff_accounts a ON a.staff_id = s.staff_id "
            "WHERE a.account_id IS NULL AND s.role <> '' ORDER BY s.staff_id")).mappings()]
        has_admin = c.execute(text("SELECT COUNT(*) FROM staff_accounts WHERE role = 'Administrator'")).scalar()
        has_analyst = c.execute(text(
            "SELECT COUNT(*) FROM staff_accounts WHERE role = 'Quality Improvement Analyst'")).scalar()
    plan = [(s["staff_id"], s["name"], JOB_TO_ROLE.get(s["role"].lower(), "Nurse"), s["staff_id"]) for s in staff]
    if not has_admin and not accounts.by_username("admin"):
        plan.append(("admin", "Administrator", "Administrator", None))
    if not has_analyst and not accounts.by_username("analyst"):
        plan.append(("analyst", "Quality Analyst", "Quality Improvement Analyst", None))
    if not plan:
        print("Every staff member already has an account. Nothing to do.")
        return
    for username, name, role, staff_id in plan:
        pw = generate_password()
        try:
            _create(username, name, role, pw, staff_id)
        except AuthError as e:
            print(f"  skipped {username}: {e.message}")
            continue
        made.append((staff_id or username, name, role, pw))
    lines = ["Initial personnel credentials (temporary - change after first sign-in).",
             "Sign in on the My follow-ups page with the Personnel ID and password.", "",
             f"{'Personnel ID':14} {'Role':28} {'Name':18} Password"]
    lines += [f"{pid:14} {role:28} {name:18} {pw}" for pid, name, role, pw in made]
    if a.out:
        out = Path(a.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"Created {len(made)} accounts. Temporary passwords written to {out} - keep it private, "
              "hand them out, then delete the file.")
    else:
        print("\n".join(lines))


def cmd_create(a):
    if a.role not in ROLES:
        raise SystemExit(f"Role must be one of: {', '.join(ROLES)}")
    try:
        acct = _create(a.username, a.full_name, a.role, _prompt_password(), a.staff_id)
    except AuthError as e:
        raise SystemExit(f"Could not create account: {e.message}")
    print(f"Created {acct['role']} account '{acct['username']}' (Personnel ID {acct['staff_id'] or acct['username']}).")


def cmd_reset(a):
    acct = accounts.by_login_id(a.personnel_id)
    if not acct:
        raise SystemExit(f"No account with Personnel ID or username '{a.personnel_id}'.")
    pw = generate_password() if a.generate else _prompt_password()
    try:
        accounts.set_password(acct["account_id"], pw, actor=CLI_ACTOR)
    except AuthError as e:
        raise SystemExit(e.message)
    print(f"Password reset for {acct['username']}; their sessions were signed out.")
    if a.generate:
        print(f"Temporary password: {pw}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list").set_defaults(fn=cmd_list)
    b = sub.add_parser("bootstrap")
    b.add_argument("--out", help="write the temporary passwords to this file instead of the screen")
    b.set_defaults(fn=cmd_bootstrap)
    c = sub.add_parser("create")
    c.add_argument("--username", required=True)
    c.add_argument("--full-name", required=True)
    c.add_argument("--role", required=True, choices=ROLES)
    c.add_argument("--staff-id")
    c.set_defaults(fn=cmd_create)
    r = sub.add_parser("reset-password")
    r.add_argument("personnel_id")
    r.add_argument("--generate", action="store_true")
    r.set_defaults(fn=cmd_reset)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
