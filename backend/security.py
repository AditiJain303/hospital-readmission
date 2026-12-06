"""Password hashing, session tokens, and login-attempt policy (Milestone A).

- Passwords: Argon2id via argon2-cffi.
- Session tokens: 32 random bytes, hex; only the SHA-256 hash is stored.
- Lockout: after MAX_FAILED consecutive failures, lock for LOCKOUT_MINUTES.
- Rate limiting: a simple in-process sliding window per key (username/ip).
"""
import hashlib
import os
import secrets
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError

_ph = PasswordHasher()

SESSION_TTL_HOURS = int(os.getenv("SESSION_TTL_HOURS", "12"))
MAX_FAILED = int(os.getenv("LOGIN_MAX_FAILED", "5"))
LOCKOUT_MINUTES = int(os.getenv("LOGIN_LOCKOUT_MINUTES", "15"))
RATE_MAX = int(os.getenv("LOGIN_RATE_MAX", "10"))          # attempts
RATE_WINDOW_SEC = int(os.getenv("LOGIN_RATE_WINDOW_SEC", "60"))

# Password policy: at least 10 chars, with a letter and a digit.
MIN_PASSWORD_LEN = 10


def now():
    # Naive UTC to match MySQL DATETIME (which stores no timezone). Using this
    # everywhere keeps stored timestamps and comparisons consistent.
    return datetime.now(timezone.utc).replace(tzinfo=None)


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _ph.verify(password_hash, password)
    except (VerifyMismatchError, InvalidHashError, Exception):
        return False


def needs_rehash(password_hash: str) -> bool:
    try:
        return _ph.check_needs_rehash(password_hash)
    except Exception:
        return False


def password_problem(password: str):
    """Return a human message if the password is too weak, else None."""
    if len(password or "") < MIN_PASSWORD_LEN:
        return f"Password must be at least {MIN_PASSWORD_LEN} characters."
    if not any(c.isalpha() for c in password):
        return "Password must contain a letter."
    if not any(c.isdigit() for c in password):
        return "Password must contain a digit."
    return None


def new_token() -> tuple[str, str]:
    """Return (raw_token, token_hash). Only the hash is persisted."""
    raw = secrets.token_hex(32)
    return raw, token_hash(raw)


def token_hash(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def session_expiry():
    return now() + timedelta(hours=SESSION_TTL_HOURS)


# --------------------------------------------------------------- rate limit ---
_attempts: dict[str, deque] = defaultdict(deque)


def rate_limited(key: str) -> bool:
    """True if `key` has exceeded RATE_MAX attempts in the window."""
    q = _attempts[key]
    cutoff = time.monotonic() - RATE_WINDOW_SEC
    while q and q[0] < cutoff:
        q.popleft()
    if len(q) >= RATE_MAX:
        return True
    q.append(time.monotonic())
    return False


def reset_rate(key: str):
    _attempts.pop(key, None)
