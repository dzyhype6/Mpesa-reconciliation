from datetime import datetime
from decimal import Decimal

import pytest

from mpesa_recon.normalize import (
    clean_text,
    extract_counterparty,
    extract_msisdn,
    is_blank,
    looks_like_receipt,
    normalize_header,
    normalize_msisdn,
    normalize_receipt,
    parse_amount,
    parse_timestamp,
)


@pytest.mark.parametrize(
    "value",
    [None, "", "   ", "-", "N/A", "null", float("nan")],
)
def test_is_blank_covers_the_placeholders_exports_use(value):
    assert is_blank(value)


def test_is_blank_is_false_for_zero():
    # 0.00 is a real amount, not a missing value.
    assert not is_blank(0)
    assert not is_blank("0.00")


def test_clean_text_collapses_whitespace():
    assert clean_text("  JOHN   KAMAU \n") == "JOHN KAMAU"
    assert clean_text("   ") is None


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("qgh4xy7z1k", "QGH4XY7Z1K"),
        (" SAF1AAA005 ", "SAF1AAA005"),
        ("SAF-1AAA-005", "SAF1AAA005"),
        ("", None),
        (None, None),
    ],
)
def test_normalize_receipt(raw, expected):
    assert normalize_receipt(raw) == expected


def test_looks_like_receipt():
    assert looks_like_receipt("QGH4XY7Z1K")
    assert not looks_like_receipt("ORD-1001")  # normalised form is ORD1001, too short
    assert not looks_like_receipt(None)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("0712345678", "254712345678"),
        ("+254712345678", "254712345678"),
        ("254712345678", "254712345678"),
        ("712345678", "254712345678"),
        ("254 712 345 678", "254712345678"),
        ("254712345678.0", "254712345678"),  # survived a trip through Excel
        ("0110123456", "254110123456"),      # newer 011x range
        ("400200", "400200"),                # paybill short code
        ("", None),
        ("not a phone", None),
        ("12345678901234", None),
    ],
)
def test_normalize_msisdn(raw, expected):
    assert normalize_msisdn(raw) == expected


@pytest.mark.parametrize(
    "details,expected",
    [
        ("Funds received from - 254712345678 JOHN KAMAU", "254712345678"),
        ("Customer Transfer to 0733111222 MARY A", "254733111222"),
        ("Pay Bill Online to 400200 - CO-OP BANK", None),
        (None, None),
    ],
)
def test_extract_msisdn_from_details(details, expected):
    assert extract_msisdn(details) == expected


@pytest.mark.parametrize(
    "details,expected",
    [
        ("Funds received from - 254712345678 JOHN KAMAU", "JOHN KAMAU"),
        ("Pay Bill Online to 400200 - CO-OPERATIVE BANK", "CO-OPERATIVE BANK"),
        ("Merchant Payment", None),
        (None, None),
    ],
)
def test_extract_counterparty(details, expected):
    assert extract_counterparty(details) == expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("1,750.00", Decimal("1750.00")),
        ("KES 1,200", Decimal("1200.00")),
        ("2500", Decimal("2500.00")),
        (2500, Decimal("2500.00")),
        (2500.5, Decimal("2500.50")),
        ("(500.00)", Decimal("-500.00")),   # accounting negative
        ("-500.00", Decimal("-500.00")),
        ("0", Decimal("0.00")),
        ("", None),
        ("-", None),
        (None, None),
        ("abc", None),
    ],
)
def test_parse_amount(raw, expected):
    assert parse_amount(raw) == expected


def test_parse_amount_always_has_two_places():
    assert str(parse_amount("1000")) == "1000.00"


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("2024-03-01 09:14:22", datetime(2024, 3, 1, 9, 14, 22)),
        ("2024-03-01", datetime(2024, 3, 1)),
        ("01/03/2024 09:14", datetime(2024, 3, 1, 9, 14)),
        ("01/03/2024 2:23 PM", datetime(2024, 3, 1, 14, 23)),
        ("1-Mar-2024", datetime(2024, 3, 1)),
        ("2024-03-01T09:14:22", datetime(2024, 3, 1, 9, 14, 22)),
        ("", None),
        ("not a date", None),
    ],
)
def test_parse_timestamp(raw, expected):
    assert parse_timestamp(raw) == expected


def test_parse_timestamp_accepts_datetime_and_strips_timezone():
    from datetime import timezone

    aware = datetime(2024, 3, 1, 9, 0, tzinfo=timezone.utc)
    assert parse_timestamp(aware) == datetime(2024, 3, 1, 9, 0)


def test_normalize_header():
    assert normalize_header("M-Pesa Receipt No.") == "mpesareceiptno"
    assert normalize_header("Paid In") == "paidin"
