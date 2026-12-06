"""Phone number validation and masking (Milestone B).

Accepts Indian numbers (with or without +91 / 0 prefixes) and international
E.164 numbers. Stores a normalised form. Masking hides the middle digits so a
number can be shown to roles without full-access permission.
"""
import re

_DIGITS = re.compile(r"\D+")


class PhoneError(ValueError):
    pass


def normalise(raw: str) -> str:
    """Return a normalised phone string, or raise PhoneError.

    Indian mobile: 10 digits starting 6-9, optionally prefixed with 0, 91, or
    +91 -> stored as +91XXXXXXXXXX.
    International: leading + and 8-15 digits -> stored as entered (digits only
    after the +).
    """
    if raw is None:
        raise PhoneError("Phone number is required.")
    s = raw.strip()
    if not s:
        raise PhoneError("Phone number is required.")

    has_plus = s.startswith("+")
    digits = _DIGITS.sub("", s)
    if not digits:
        raise PhoneError("Phone number must contain digits.")

    if has_plus:
        # International E.164: + then country code + subscriber, 8-15 digits.
        if s.startswith("+91"):
            return _india(digits[2:] if digits.startswith("91") else digits)
        if not 8 <= len(digits) <= 15:
            raise PhoneError("International numbers must have 8 to 15 digits after the country code.")
        return "+" + digits

    # No '+': treat as Indian, tolerating 0 / 91 prefixes.
    if digits.startswith("91") and len(digits) == 12:
        return _india(digits[2:])
    if digits.startswith("0") and len(digits) == 11:
        return _india(digits[1:])
    return _india(digits)


def _india(ten: str) -> str:
    if len(ten) != 10 or ten[0] not in "6789":
        raise PhoneError("Indian mobile numbers must be 10 digits starting with 6-9.")
    return "+91" + ten


def validate(raw: str) -> str:
    """Alias that returns the normalised number (raises PhoneError on bad input)."""
    return normalise(raw)


def mask(phone: str) -> str:
    """Hide the middle of a stored number: +91XXX****89 style. None -> None."""
    if not phone:
        return phone
    plus = phone.startswith("+")
    digits = _DIGITS.sub("", phone)
    if len(digits) <= 4:
        return ("+" if plus else "") + "*" * len(digits)
    keep_front = 3 if len(digits) >= 7 else 1
    keep_back = 2
    masked = digits[:keep_front] + "*" * (len(digits) - keep_front - keep_back) + digits[-keep_back:]
    return ("+" if plus else "") + masked
