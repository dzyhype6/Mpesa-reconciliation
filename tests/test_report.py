import csv
import json
from decimal import Decimal

from mpesa_recon.matcher import reconcile

from .conftest import ledger, mpesa

EXPECTED_FILES = {
    "matched.csv",
    "amount_mismatches.csv",
    "duplicates.csv",
    "missing_in_ledger.csv",
    "missing_in_statement.csv",
    "skipped_rows.csv",
    "summary.json",
}


def build_report():
    """A report with one row in every bucket."""
    return reconcile(
        [
            mpesa(1, "2500.00", receipt="SAF1AAA001", timestamp="2024-03-01T09:00:00"),
            mpesa(2, "1200.00", receipt="SAF1AAA002", timestamp="2024-03-01T11:00:00"),
            mpesa(3, "800.00", receipt="SAF1AAA003", timestamp="2024-03-02T08:00:00"),
            mpesa(4, "2500.00", receipt="SAF1AAA001", timestamp="2024-03-01T09:00:00"),
        ],
        [
            ledger(1, "2500.00", receipt="SAF1AAA001", timestamp="2024-03-01T09:05:00"),
            ledger(2, "1250.00", receipt="SAF1AAA002", timestamp="2024-03-01T11:05:00"),
            ledger(3, "6400.00", receipt="SAF1AAA099", timestamp="2024-03-04T10:00:00"),
        ],
    )


def test_summary_counts_every_bucket():
    summary = build_report().summary()

    assert summary["matched"] == 2
    assert summary["amount_mismatches"] == 1
    assert summary["duplicates"] == 1
    assert summary["missing_in_ledger"] == 1
    assert summary["missing_in_statement"] == 1
    assert summary["exceptions"] == 4
    assert summary["balanced"] is False


def test_row_counts_include_duplicates():
    report = build_report()

    assert report.statement_count == 4
    assert report.ledger_count == 3


def test_totals_and_difference():
    report = build_report()

    # Matched 2500 + 1200 + unmatched 800.
    assert report.statement_total == Decimal("4500.00")
    # Matched 2500 + 1250 + unmatched 6400.
    assert report.ledger_total == Decimal("10150.00")
    assert report.summary()["difference"] == "5650.00"


def test_a_clean_run_is_balanced():
    report = reconcile(
        [mpesa(1, "2500.00", receipt="SAF1AAA001")],
        [ledger(1, "2500.00", receipt="SAF1AAA001")],
    )

    assert report.is_balanced
    assert report.summary()["exceptions"] == 0
    assert report.match_rate == 1.0


def test_amount_mismatches_are_excluded_from_clean_matches():
    report = build_report()

    assert len(report.matches) == 2
    assert len(report.clean_matches) == 1
    assert len(report.amount_mismatches) == 1


def test_render_text_shows_the_buckets_that_have_rows():
    text = build_report().render_text()

    assert "Amount mismatches (1)" in text
    assert "Duplicate receipts (1)" in text
    assert "Missing in ledger (1)" in text
    assert "Missing in statement (1)" in text
    assert "Matched by heuristic" not in text  # no heuristic matches here


def test_render_text_announces_a_clean_run():
    report = reconcile(
        [mpesa(1, "2500.00", receipt="SAF1AAA001")],
        [ledger(1, "2500.00", receipt="SAF1AAA001")],
    )

    assert "No exceptions" in report.render_text()


def test_render_text_truncates_long_buckets():
    report = reconcile([mpesa(row, "100.00") for row in range(1, 8)], [])
    text = report.render_text(limit=3)

    assert "... 4 more" in text


def test_json_is_serialisable_and_round_trips():
    data = json.loads(build_report().to_json())

    assert data["summary"]["matched"] == 2
    assert len(data["missing_in_ledger"]) == 1
    assert data["duplicates"][0]["first_seen_row"] == 1


def test_write_files_creates_every_bucket(tmp_path):
    written = build_report().write_files(tmp_path / "out")

    assert {path.name for path in written} == EXPECTED_FILES
    assert all(path.exists() for path in written)


def test_written_csv_contents_are_readable(tmp_path):
    build_report().write_files(tmp_path / "out")

    with (tmp_path / "out" / "amount_mismatches.csv").open(encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))

    assert len(rows) == 1
    assert rows[0]["receipt"] == "SAF1AAA002"
    assert rows[0]["amount_delta"] == "50.00"


def test_empty_buckets_still_get_a_file(tmp_path):
    report = reconcile(
        [mpesa(1, "2500.00", receipt="SAF1AAA001")],
        [ledger(1, "2500.00", receipt="SAF1AAA001")],
    )
    report.write_files(tmp_path / "out")

    duplicates = (tmp_path / "out" / "duplicates.csv").read_text(encoding="utf-8")
    assert duplicates.strip() == "(empty)"


def test_summary_json_matches_the_in_memory_summary(tmp_path):
    report = build_report()
    report.write_files(tmp_path / "out")

    on_disk = json.loads((tmp_path / "out" / "summary.json").read_text(encoding="utf-8"))
    assert on_disk["summary"] == report.summary()
