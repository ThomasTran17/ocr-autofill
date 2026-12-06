"""Per-field value cleanup/normalization."""

from __future__ import annotations

import re

_DIGITS = re.compile(r"\D+")
_SPACES = re.compile(r"\s+")

# Characters that RapidOCR commonly confuses with digits.  The mapping is only
# applied when we normalise a phone number, never to free-form text.
_OCR_TO_DIGIT = str.maketrans(
    {
        "O": "0",
        "Q": "0",
        "D": "0",
        "I": "1",
        "L": "1",
        "|": "1",
        "!": "1",
        "S": "5",
        "B": "8",
        "Z": "2",
        "G": "6",
    }
)


def trim(value: str) -> str:
    return value.strip().strip(" .,:;-–—_")


def normalize_spaces(value: str) -> str:
    return _SPACES.sub(" ", value).strip()


def digits_only(value: str) -> str:
    return _DIGITS.sub("", value)


def uppercase(value: str) -> str:
    return value.upper()


def lowercase(value: str) -> str:
    return value.lower()


def phone_digits(value: str | None) -> str:
    """Map OCR confusions and keep only digits."""

    if not value:
        return ""
    return digits_only(value.upper().translate(_OCR_TO_DIGIT))


def canonical_phone(value: str | None) -> str | None:
    """Return a canonical Vietnamese phone number or ``None`` if invalid.

    Accepted inputs:
    * 10 digits starting with ``0`` (the normal local format).
    * 9 digits (the leading ``0`` was lost by OCR) -> prepend ``0``.
    * 11 digits starting with ``84`` -> convert to the local ``0`` format.
    """

    digits = phone_digits(value)
    if len(digits) == 9 and digits[0] in "35789":
        return "0" + digits
    if len(digits) == 10 and digits[0] == "0":
        return digits
    if len(digits) == 11 and digits.startswith("84"):
        return "0" + digits[2:]
    return None


def is_valid_phone(value: str | None) -> bool:
    return canonical_phone(value) is not None


def normalize_phone(value: str) -> str:
    """Post-process operation used by the phone field config."""

    canonical = canonical_phone(value)
    if canonical is not None:
        return canonical
    # Keep the raw digits so the review screen can show what OCR produced.
    return phone_digits(value)


_OPERATIONS = {
    "trim": trim,
    "normalize_spaces": normalize_spaces,
    "digits_only": digits_only,
    "uppercase": uppercase,
    "lowercase": lowercase,
    "normalize_phone": normalize_phone,
}


def apply_postprocess(value: str | None, operations: list[str] | None) -> str:
    if value is None:
        return ""
    result = value
    for operation in operations or []:
        func = _OPERATIONS.get(operation)
        if func is not None:
            result = func(result)
    return result
