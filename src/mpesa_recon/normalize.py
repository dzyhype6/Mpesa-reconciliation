"""Value normalisation helpers.

Statement exports and internal ledgers rarely agree on formatting: phone
numbers appear as ``0712345678``, ``+254712345678`` or (after a trip through
Excel) ``254712345678.0``; amounts carry thousand separators and currency
prefixes; timestamps use half a dozen layouts. Everything is funnelled through
here so the matcher only ever sees canonical values.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

TWO_PLACES = Decimal("0.01")

# M-Pesa receipt codes are 10 alphanumeric characters, e.g. "QGH4XY7Z1K".
RECEIPT_RE = re.compile(r"^[A-Z0-9]{8,12}$")

# Kenyan MSISDNs in any of the forms the exports use.
_MSISDN_RE = re.compile(r"(?:\+?254|0)(7\d{8}|1\d{8})")

# Trailing ".0" left behind when a numeric column round-trips through Excel.
_EXCEL_FLOAT_RE = re.compile(r"^(\d+)\.0+$")

_AMOUNT_STRIP_RE = re.compile(r"[^\d.\-()]")

_TIMESTAMP_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d",
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y %H:%M",
    "%d/%m/%Y %I:%M:%S %p",
    "%d/%m/%Y %I:%M %p",
    "%d/%m/%Y",
    "%d-%m-%Y %H:%M:%S",
    "%d-%m-%Y %H:%M",
    "%d-%m-%Y",
    "%d-%b-%Y %H:%M:%S",
    "%d-%b-%Y %H:%M",
    "%d-%b-%Y",
    "%d %b %Y %H:%M:%S",
    "%d %b %Y",
    "%m/%d/%Y %H:%M:%S",
)


def is_blank(value: Any) -> bool:
    """True for ``None``, NaN, empty strings and the placeholder dashes."""
    if value is None:
        return True
    # NaN is the only value that is not equal to itself; catches float("nan")
    # and pandas' missing markers without importing pandas here.
    if isinstance(value, float) and value != value:
        return True
    if value is ...:
        return True
    text = str(value).strip()
    return text == "" or text in {"-", "--", "n/a", "N/A", "NaN", "None", "null"}


def clean_text(value: Any) -> str | None:
    """Collapse whitespace and return ``None`` for blanks."""
    if is_blank(value):
        return None
    return re.sub(r"\s+", " ", str(value)).strip()


def normalize_receipt(value: Any) -> str | None:
    """Canonical receipt code: upper case, no separators.

    Returns ``None`` for blanks so callers can distinguish "no receipt" from
    "receipt that happens to be empty text".
    """
    text = clean_text(value)
    if text is None:
        return None
    compact = re.sub(r"[\s\-_/]", "", text).upper()
    return compact or None


def looks_like_receipt(value: str | None) -> bool:
    """Whether a normalised value has the shape of an M-Pesa receipt code."""
    return bool(value) and bool(RECEIPT_RE.match(value or ""))


def normalize_msisdn(value: Any) -> str | None:
    """Canonicalise a Kenyan mobile number to ``2547XXXXXXXX``.

    Paybill/till numbers (5-7 digits) are kept as digits so they can still be
    compared, and anything that is not recognisably a phone number returns
    ``None`` rather than a partially-mangled string.
    """
    text = clean_text(value)
    if text is None:
        return None

    excel_float = _EXCEL_FLOAT_RE.match(text)
    if excel_float:
        text = excel_float.group(1)

    digits = re.sub(r"[^\d]", "", text)
    if not digits:
        return None

    if len(digits) == 12 and digits.startswith("254"):
        return digits
    if len(digits) == 10 and digits.startswith("0"):
        return "254" + digits[1:]
    if len(digits) == 9 and digits[0] in "71":
        return "254" + digits
    # Short codes: paybill, till and shortcode identifiers.
    if 5 <= len(digits) <= 7:
        return digits
    return None


def extract_msisdn(text: Any) -> str | None:
    """Pull a phone number out of a free-text description.

    M-Pesa packs the counterparty into ``Details``, e.g.
    ``"Funds received from - 254712345678 JOHN DOE"``.
    """
    cleaned = clean_text(text)
    if cleaned is None:
        return None
    match = _MSISDN_RE.search(cleaned)
    if match:
        return "254" + match.group(1)
    return None


def extract_counterparty(text: Any) -> str | None:
    """Best-effort counterparty name from an M-Pesa ``Details`` string."""
    cleaned = clean_text(text)
    if cleaned is None:
        return None

    # Drop everything up to and including the phone number when present.
    match = _MSISDN_RE.search(cleaned)
    if match:
        remainder = cleaned[match.end():].strip(" -–")
        return remainder or None

    # "Pay Bill Online to 400200 - Co-operative Bank" style.
    parts = re.split(r"\s+-\s+", cleaned, maxsplit=1)
    if len(parts) == 2 and parts[1].strip():
        return parts[1].strip()
    return None


def parse_amount(value: Any) -> Decimal | None:
    """Parse a money value into a 2-decimal ``Decimal``.

    Handles thousand separators, currency prefixes (``KES 1,200.00``) and
    accounting negatives (``(500.00)``).
    """
    if is_blank(value):
        return None
    if isinstance(value, Decimal):
        return value.quantize(TWO_PLACES)
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return Decimal(str(value)).quantize(TWO_PLACES)

    text = str(value).strip()
    negative = text.startswith("(") and text.endswith(")")
    stripped = _AMOUNT_STRIP_RE.sub("", text).replace("(", "").replace(")", "")
    if stripped in {"", "-", "."}:
        return None
    try:
        amount = Decimal(stripped)
    except InvalidOperation:
        return None
    if negative:
        amount = -amount
    return amount.quantize(TWO_PLACES)


def parse_timestamp(value: Any) -> datetime | None:
    """Parse a timestamp from any of the layouts the exports use."""
    if is_blank(value):
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)

    # pandas.Timestamp and numpy datetimes expose to_pydatetime().
    to_pydatetime = getattr(value, "to_pydatetime", None)
    if callable(to_pydatetime):
        try:
            return to_pydatetime().replace(tzinfo=None)
        except (ValueError, OverflowError):
            return None

    text = clean_text(value)
    if text is None:
        return None
    for fmt in _TIMESTAMP_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text).replace(tzinfo=None)
    except ValueError:
        return None


def normalize_header(name: Any) -> str:
    """Reduce a column header to lowercase alphanumerics for alias matching."""
    return re.sub(r"[^a-z0-9]", "", str(name).lower())
