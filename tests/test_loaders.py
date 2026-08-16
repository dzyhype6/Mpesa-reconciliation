from decimal import Decimal

import pytest

from mpesa_recon.loaders import (
    LoaderError,
    describe_columns,
    load_ledger,
    load_statement,
)
from mpesa_recon.models import Source

MINIMAL_STATEMENT = """
Receipt No.,Completion Time,Details,Transaction Status,Paid In,Withdrawn
SAF1AAA001,2024-03-01 09:14:22,Funds received from - 254712345678 JOHN KAMAU,Completed,2500.00,
SAF1AAA002,2024-03-01 12:00:00,Pay Bill Online to 400200 - CO-OP BANK,Completed,,1500.00
"""


def test_reads_statement_with_metadata_preamble(statement_path):
    result = load_statement(statement_path)

    # The header is on line 6, under four metadata lines and a blank one.
    assert result.column_map["receipt"] == "Receipt No."
    assert result.column_map["timestamp"] == "Completion Time"
    assert result.transactions[0].row == 7


def test_paid_in_is_positive_and_withdrawn_is_negative(write_csv):
    path = write_csv("statement.csv", MINIMAL_STATEMENT)
    transactions = load_statement(path).transactions

    assert transactions[0].amount == Decimal("2500.00")
    assert transactions[1].amount == Decimal("-1500.00")


def test_withdrawn_column_already_signed_is_not_double_negated(write_csv):
    path = write_csv(
        "statement.csv",
        """
Receipt No.,Completion Time,Paid In,Withdrawn
SAF1AAA001,2024-03-01 09:00:00,,-1500.00
""",
    )
    assert load_statement(path).transactions[0].amount == Decimal("-1500.00")


def test_party_and_name_fall_back_to_the_details_column(write_csv):
    path = write_csv("statement.csv", MINIMAL_STATEMENT)
    transaction = load_statement(path).transactions[0]

    assert transaction.party == "254712345678"
    assert transaction.name == "JOHN KAMAU"


def test_non_settled_rows_are_skipped_with_a_reason(statement_path):
    result = load_statement(statement_path)

    assert [s.reason for s in result.skipped] == ["status=Failed"]
    assert all(t.receipt != "SAF1AAA007" for t in result.transactions)


def test_non_settled_rows_can_be_kept(statement_path):
    result = load_statement(statement_path, drop_non_settled=False)

    assert result.skipped == []
    assert any(t.receipt == "SAF1AAA007" for t in result.transactions)


def test_rows_without_a_parsable_amount_are_reported_not_dropped(write_csv):
    path = write_csv(
        "statement.csv",
        """
Receipt No.,Completion Time,Paid In,Withdrawn
SAF1AAA001,2024-03-01 09:00:00,2500.00,
SAF1AAA002,2024-03-01 10:00:00,,
""",
    )
    result = load_statement(path)

    assert len(result.transactions) == 1
    assert result.skipped[0].row == 3
    assert result.skipped[0].reason == "no parsable amount"


def test_blank_lines_are_ignored_entirely(write_csv):
    path = write_csv(
        "statement.csv",
        """
Receipt No.,Completion Time,Paid In,Withdrawn
SAF1AAA001,2024-03-01 09:00:00,2500.00,
,,,
SAF1AAA002,2024-03-01 10:00:00,1000.00,
""",
    )
    result = load_statement(path)

    assert len(result.transactions) == 2
    assert result.skipped == []


def test_ledger_columns_resolve_by_alias(ledger_path):
    result = load_ledger(ledger_path)

    assert result.column_map == {
        "amount": "Amount",
        "name": "Customer",
        "party": "Phone",
        "receipt": "M-Pesa Code",
        "reference": "Order ID",
        "status": "Status",
        "timestamp": "Paid At",
    }


def test_ledger_receipt_is_normalised_on_load(ledger_path):
    result = load_ledger(ledger_path)
    order_1004 = next(t for t in result.transactions if t.reference == "ORD-1004")

    # Stored in the file as "saf1aaa005 ".
    assert order_1004.receipt == "SAF1AAA005"


def test_column_overrides_win_over_aliases(write_csv):
    path = write_csv(
        "ledger.csv",
        """
Order ID,Customer,Amount,Paid At,Gateway Token
ORD-1,John,100.00,2024-03-01,SAF1AAA001
""",
    )
    result = load_ledger(path, column_overrides={"receipt": "Gateway Token"})

    assert result.column_map["receipt"] == "Gateway Token"
    assert result.transactions[0].receipt == "SAF1AAA001"


def test_unknown_override_column_raises_with_a_helpful_message(write_csv):
    path = write_csv("ledger.csv", "Order ID,Amount\nORD-1,100.00")

    with pytest.raises(LoaderError, match="Nope.*is not in the file"):
        load_ledger(path, column_overrides={"receipt": "Nope"})


def test_file_without_an_amount_column_raises(write_csv):
    path = write_csv("ledger.csv", "Order ID,Customer\nORD-1,John")

    with pytest.raises(LoaderError, match="no amount column"):
        load_ledger(path)


def test_missing_file_raises_loader_error(tmp_path):
    with pytest.raises(LoaderError, match="file not found"):
        load_ledger(tmp_path / "nope.csv")


def test_excel_files_keep_native_types(tmp_path):
    pd = pytest.importorskip("pandas")
    pytest.importorskip("openpyxl")

    path = tmp_path / "ledger.xlsx"
    pd.DataFrame(
        {
            "Order ID": ["ORD-1"],
            "Phone": [254712345678],           # numeric, as Excel stores it
            "Amount": [2500.5],
            "Paid At": [pd.Timestamp("2024-03-01 09:14:22")],
            "M-Pesa Code": ["SAF1AAA001"],
        }
    ).to_excel(path, index=False)

    transaction = load_ledger(path).transactions[0]

    assert transaction.party == "254712345678"
    assert transaction.amount == Decimal("2500.50")
    assert transaction.timestamp.hour == 9


def test_describe_columns_lists_both_sources(statement_path, ledger_path):
    text = describe_columns([load_statement(statement_path), load_ledger(ledger_path)])

    assert "mpesa:" in text and "ledger:" in text
    assert "receipt      <- Receipt No." in text


def test_source_is_recorded_on_every_transaction(statement_path):
    result = load_statement(statement_path)
    assert {t.source for t in result.transactions} == {Source.MPESA}
