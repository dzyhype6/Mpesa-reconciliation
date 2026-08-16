"""End-to-end tests driving the CLI over the example files."""

import json

import pytest

from mpesa_recon.cli import EXIT_ERROR, EXIT_EXCEPTIONS, EXIT_OK, main


def run_cli(capsys, *argv):
    code = main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_example_files_reconcile_into_the_expected_buckets(
    capsys, statement_path, ledger_path
):
    code, out, _ = run_cli(capsys, str(statement_path), str(ledger_path), "-f", "json")
    summary = json.loads(out)["summary"]

    assert code == EXIT_OK
    assert summary == {
        "statement_rows": 9,
        "ledger_rows": 8,
        "matched": 6,
        "matched_exact_amount": 5,
        "matched_by_receipt": 4,
        "matched_by_heuristic": 2,
        "amount_mismatches": 1,
        "duplicates": 2,
        "missing_in_ledger": 2,
        "missing_in_statement": 1,
        "skipped_rows": 1,
        "exceptions": 6,
        "match_rate": 0.6667,
        "statement_total": "3950.00",
        "ledger_total": "24600.00",
        "difference": "20650.00",
        "missing_in_ledger_total": "-14200.00",
        "missing_in_statement_total": "6400.00",
        "balanced": False,
    }


def test_text_report_is_the_default(capsys, statement_path, ledger_path):
    _, out, _ = run_cli(capsys, str(statement_path), str(ledger_path))

    assert "M-Pesa reconciliation" in out
    assert "Missing in ledger" in out


def test_explain_prints_the_resolved_columns(capsys, statement_path, ledger_path):
    _, out, _ = run_cli(capsys, str(statement_path), str(ledger_path), "--explain")

    assert "receipt      <- Receipt No." in out
    assert "receipt      <- M-Pesa Code" in out


def test_out_dir_writes_the_bundle(capsys, tmp_path, statement_path, ledger_path):
    out_dir = tmp_path / "out"
    code, _, err = run_cli(
        capsys, str(statement_path), str(ledger_path), "-o", str(out_dir)
    )

    assert code == EXIT_OK
    assert "Wrote 7 files" in err
    assert (out_dir / "summary.json").exists()
    assert (out_dir / "missing_in_ledger.csv").read_text(encoding="utf-8").count("\n") == 3


def test_fail_on_exception_sets_the_exit_code(capsys, statement_path, ledger_path):
    code, _, _ = run_cli(
        capsys, str(statement_path), str(ledger_path), "--fail-on-exception"
    )

    assert code == EXIT_EXCEPTIONS


def test_fail_on_exception_stays_zero_when_clean(capsys, write_csv):
    statement = write_csv(
        "statement.csv",
        """
Receipt No.,Completion Time,Paid In,Withdrawn
SAF1AAA001,2024-03-01 09:00:00,2500.00,
""",
    )
    ledger = write_csv(
        "ledger.csv",
        """
Order ID,Amount,Paid At,M-Pesa Code
ORD-1,2500.00,2024-03-01 09:05:00,SAF1AAA001
""",
    )
    code, out, _ = run_cli(capsys, str(statement), str(ledger), "--fail-on-exception")

    assert code == EXIT_OK
    assert "No exceptions" in out


def test_no_heuristics_reduces_the_matches(capsys, statement_path, ledger_path):
    _, out, _ = run_cli(
        capsys, str(statement_path), str(ledger_path), "-f", "json", "--no-heuristics"
    )
    summary = json.loads(out)["summary"]

    assert summary["matched"] == 4
    assert summary["matched_by_heuristic"] == 0


def test_window_hours_narrows_the_party_match(capsys, statement_path, ledger_path):
    # Grace Wanjiku's payment lands 16.5h before the ledger records it.
    _, out, _ = run_cli(
        capsys, str(statement_path), str(ledger_path), "-f", "json", "--window-hours", "4"
    )
    summary = json.loads(out)["summary"]

    assert summary["matched"] == 5
    assert summary["missing_in_ledger"] == 3


def test_keep_non_settled_includes_the_failed_row(capsys, statement_path, ledger_path):
    _, out, _ = run_cli(
        capsys, str(statement_path), str(ledger_path), "-f", "json", "--keep-non-settled"
    )
    summary = json.loads(out)["summary"]

    assert summary["skipped_rows"] == 0
    assert summary["statement_rows"] == 10


def test_missing_file_exits_with_an_error(capsys, ledger_path, tmp_path):
    code, _, err = run_cli(capsys, str(tmp_path / "nope.csv"), str(ledger_path))

    assert code == EXIT_ERROR
    assert "file not found" in err


def test_bad_column_mapping_exits_with_an_error(capsys, statement_path, ledger_path):
    code, _, err = run_cli(
        capsys, str(statement_path), str(ledger_path), "--map-ledger", "receipt"
    )

    assert code == EXIT_ERROR
    assert "field=Header" in err


@pytest.mark.parametrize("value", ["abc", "-1"])
def test_invalid_tolerance_exits_with_an_error(
    capsys, statement_path, ledger_path, value
):
    code, _, err = run_cli(
        capsys, str(statement_path), str(ledger_path), "--tolerance", value
    )

    assert code == EXIT_ERROR
    assert "tolerance" in err
