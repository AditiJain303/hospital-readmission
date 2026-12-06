"""Full logical backup of the MySQL database with mysqldump.

    python -m backend.backup_db                  # writes backups/readmission_<timestamp>.sql
    python -m backend.backup_db --label pre_migration

Restore (PowerShell, from the project folder):
    Get-Content backups\\<file>.sql | mysql -u root -p
The dump includes CREATE DATABASE, so it restores into `readmission`.
The password is passed to mysqldump through the MYSQL_PWD environment variable,
so it never appears on the command line.
"""
import argparse
import datetime as dt
import os
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

from .settings import DB_URL, ROOT

CANDIDATES = [
    r"C:\Program Files\MySQL\MySQL Server 8.0\bin\mysqldump.exe",
    r"C:\Program Files\MySQL\MySQL Server 8.4\bin\mysqldump.exe",
    r"C:\Program Files\MySQL\MySQL Server 9.0\bin\mysqldump.exe",
]


def find_mysqldump():
    exe = shutil.which("mysqldump")
    if exe:
        return exe
    return next((c for c in CANDIDATES if Path(c).exists()), None)


def backup(label="backup") -> Path:
    u = urlparse(DB_URL.replace("mysql+pymysql", "mysql"))
    if not u.scheme.startswith("mysql"):
        raise SystemExit("Backups are only supported for MySQL databases.")
    exe = find_mysqldump()
    if not exe:
        raise SystemExit("mysqldump was not found. Install MySQL Server tools or add mysqldump to PATH.")
    out_dir = ROOT / "backups"
    out_dir.mkdir(exist_ok=True)
    out = out_dir / f"{u.path.lstrip('/')}_{label}_{dt.datetime.now():%Y%m%d_%H%M%S}.sql"
    env = {**os.environ, "MYSQL_PWD": unquote(u.password or "")}
    with open(out, "wb") as f:
        r = subprocess.run([exe, "-h", u.hostname or "localhost", "-P", str(u.port or 3306),
                            "-u", unquote(u.username or "root"), "--single-transaction",
                            "--routines", "--triggers", "--set-gtid-purged=OFF",
                            "--databases", u.path.lstrip("/")],
                           stdout=f, stderr=subprocess.PIPE, env=env)
    if r.returncode != 0:
        out.unlink(missing_ok=True)
        raise SystemExit(f"Backup failed: {r.stderr.decode(errors='replace').strip()[:500]}")
    tail = out.read_bytes()[-200:]
    if b"Dump completed" not in tail:
        raise SystemExit(f"Backup at {out} looks incomplete; not continuing.")
    return out


def main():
    ap = argparse.ArgumentParser(description="Back up the readmission database with mysqldump.")
    ap.add_argument("--label", default="backup")
    path = backup(ap.parse_args().label)
    print(f"Backup written: {path} ({path.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    sys.exit(main())
