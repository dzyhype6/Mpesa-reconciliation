from datetime import timedelta
from decimal import Decimal

import pytest

from mpesa_recon.matcher import MatchConfig, reconcile, split_duplicates
from mpesa_recon.models import MatchRule

from .conftest import ledger, mpesa


def test_exact_receipt_match():
    report = reconcile(
        [mpesa(1, "2500.00", receipt="SAF1AAA001")],
        [ledger(1, "2500.00", receipt="SAF1AAA001")],
    )

    assert len(report.clean_matches) == 1
    assert report.matches[0].rule is MatchRule.RECEIPT
    assert report.matches[0].confidence == 1.0
    assert report.is_balanced


def test_receipt_match_survives_wildly_different_timestamps():
    # A receipt code is proof of identity; the ledger may be dated whenever.
    report = reconcile(
        [mpesa(1, "2500.00", receipt="SAF1AAA001", timestamp="2024-03-01T09:00:00")],
        [ledger(1, "2500.00", receipt="SAF1AAA001", timestamp="2024-06-01T09:00:00")],
    )

    assert len(report.matches) == 1


def test_matched_receipt_with_different_amount_is_a_mismatch_not_a_miss():
    report = reconcile(
        [mpesa(1, "1200.00", receipt="SAF1AAA002")],
        [ledger(1, "1250.00", receipt="SAF1AAA002")],
    )

    assert report.unmatched_statement == []
    assert len(report.amount_mismatches) == 1
    assert report.amount_mismatches[0].amount_delta == Decimal("50.00")
    assert not report.is_balanced


def test_amount_delta_compares_magnitudes_by_default():
    # Statement signs money-out negative; the ledger records it positive.
    report = reconcile(
        [mpesa(1, "-15000.00", receipt="SAF1AAA006")],
        [ledger(1, "15000.00", receipt="SAF1AAA006")],
    )

    assert report.amount_mismatches == []


def test_signed_mode_treats_direction_as_a_mismatch():
    report = reconcile(
        [mpesa(1, "-15000.00", receipt="SAF1AAA006")],
        [ledger(1, "15000.00", receipt="SAF1AAA006")],
        MatchConfig(match_signed=True),
    )

    assert len(report.amount_mismatches) == 1


def test_receipt_falls_back_to_a_receipt_shaped_reference_column():
    report = reconcile(
        [mpesa(1, "3200.00", receipt="SAF1AAA005")],
        [ledger(1, "3200.00", reference="SAF1AAA005")],
    )

    assert len(report.matches) == 1
    assert report.matches[0].rule is MatchRule.RECEIPT


def test_reference_that_is_not_receipt_shaped_is_not_used_as_one():
    report = reconcile(
        [mpesa(1, "3200.00", receipt="ORD1001")],
        [ledger(1, "3200.00", reference="ORD-1001")],
    )

    assert report.matches == []


# -- duplicates ------------------------------------------------------------


def test_split_duplicates_keeps_the_earliest_row():
    unique, duplicates = split_duplicates(
        [
            mpesa(11, "3200.00", receipt="SAF1AAA005"),
            mpesa(13, "3200.00", receipt="SAF1AAA005"),
        ]
    )

    assert [t.row for t in unique] == [11]
    assert duplicates[0].transaction.row == 13
    assert duplicates[0].first_seen_row == 11


def test_records_without_a_receipt_are_never_treated_as_duplicates():
    unique, duplicates = split_duplicates(
        [mpesa(1, "100.00"), mpesa(2, "100.00")]
    )

    assert len(unique) == 2
    assert duplicates == []


def test_duplicates_do_not_consume_a_ledger_row():
    report = reconcile(
        [
            mpesa(1, "3200.00", receipt="SAF1AAA005"),
            mpesa(2, "3200.00", receipt="SAF1AAA005"),
        ],
        [ledger(1, "3200.00", receipt="SAF1AAA005")],
    )

    assert len(report.matches) == 1
    assert len(report.duplicates) == 1
    assert report.unmatched_ledger == []


# -- pass 2: party + amount + time window ----------------------------------


def test_party_window_match_within_the_window():
    report = reconcile(
        [mpesa(1, "5000.00", party="254799001122", timestamp="2024-03-02T16:30:41")],
        [ledger(1, "5000.00", party="254799001122", timestamp="2024-03-03T09:00:00")],
    )

    assert report.matches[0].rule is MatchRule.AMOUNT_PARTY_WINDOW
    assert report.matches[0].confidence < 1.0


def test_party_window_match_rejected_outside_the_window():
    report = reconcile(
        [mpesa(1, "5000.00", party="254799001122", timestamp="2024-03-02T16:30:00")],
        [ledger(1, "5000.00", party="254799001122", timestamp="2024-03-09T09:00:00")],
        MatchConfig(time_window=timedelta(hours=48)),
    )

    assert report.matches == []
    assert len(report.unmatched_statement) == 1
    assert len(report.unmatched_ledger) == 1


def test_party_window_picks_the_nearest_candidate_in_time():
    report = reconcile(
        [mpesa(1, "5000.00", party="254799001122", timestamp="2024-03-02T12:00:00")],
        [
            ledger(1, "5000.00", party="254799001122", timestamp="2024-03-03T18:00:00"),
            ledger(2, "5000.00", party="254799001122", timestamp="2024-03-02T13:00:00"),
        ],
    )

    assert report.matches[0].ledger.row == 2


def test_a_different_payer_is_never_matched_by_any_pass():
    # Same amount, same minute, but a different phone number: the later
    # amount+date pass must not overrule that.
    report = reconcile(
        [mpesa(1, "5000.00", party="254799001122", timestamp="2024-03-02T12:00:00")],
        [ledger(1, "5000.00", party="254700000000", timestamp="2024-03-02T12:05:00")],
    )

    assert report.matches == []


def test_amount_date_pass_still_matches_when_one_side_has_no_payer():
    # A missing phone number is not evidence against the pairing.
    report = reconcile(
        [mpesa(1, "5000.00", party="254799001122", timestamp="2024-03-02T12:00:00")],
        [ledger(1, "5000.00", timestamp="2024-03-02T00:00:00")],
    )

    assert report.matches[0].rule is MatchRule.AMOUNT_DATE_UNIQUE


# -- pass 3: amount + date, unique both ways -------------------------------


def test_amount_date_match_when_unambiguous():
    report = reconcile(
        [mpesa(1, "4500.00", timestamp="2024-03-05T14:20:00")],
        [ledger(1, "4500.00", timestamp="2024-03-05T00:00:00")],
    )

    assert report.matches[0].rule is MatchRule.AMOUNT_DATE_UNIQUE


def test_amount_date_match_refused_when_ambiguous():
    # Two identical payments on one day: pairing them arbitrarily would hide
    # a real exception, so both are left for a human.
    report = reconcile(
        [
            mpesa(1, "1000.00", timestamp="2024-03-05T09:00:00"),
            mpesa(2, "1000.00", timestamp="2024-03-05T15:00:00"),
        ],
        [ledger(1, "1000.00", timestamp="2024-03-05T10:00:00")],
    )

    assert report.matches == []
    assert len(report.unmatched_statement) == 2
    assert len(report.unmatched_ledger) == 1


def test_amount_date_match_needs_the_same_day():
    report = reconcile(
        [mpesa(1, "4500.00", timestamp="2024-03-05T23:59:00")],
        [ledger(1, "4500.00", timestamp="2024-03-06T00:01:00")],
    )

    assert report.matches == []


def test_records_without_timestamps_are_left_unmatched_by_heuristics():
    report = reconcile(
        [mpesa(1, "4500.00", party="254712345678")],
        [ledger(1, "4500.00", party="254712345678")],
    )

    assert report.matches == []


# -- configuration ---------------------------------------------------------


def test_heuristics_can_be_disabled():
    report = reconcile(
        [mpesa(1, "5000.00", party="254799001122", timestamp="2024-03-02T16:30:00")],
        [ledger(1, "5000.00", party="254799001122", timestamp="2024-03-02T16:35:00")],
        MatchConfig(enable_heuristics=False),
    )

    assert report.matches == []


def test_tolerance_allows_a_small_difference_to_pair():
    config = MatchConfig(amount_tolerance=Decimal("1.00"))
    report = reconcile(
        [mpesa(1, "5000.00", party="254799001122", timestamp="2024-03-02T16:30:00")],
        [ledger(1, "4999.50", party="254799001122", timestamp="2024-03-02T16:35:00")],
        config,
    )

    assert len(report.matches) == 1
    # Pairing within tolerance still reports the difference.
    assert report.matches[0].amount_delta == Decimal("-0.50")


def test_tolerance_is_respected_as_an_upper_bound():
    config = MatchConfig(amount_tolerance=Decimal("0.40"))
    report = reconcile(
        [mpesa(1, "5000.00", party="254799001122", timestamp="2024-03-02T16:30:00")],
        [ledger(1, "4999.50", party="254799001122", timestamp="2024-03-02T16:35:00")],
        config,
    )

    assert report.matches == []


@pytest.mark.parametrize(
    "kwargs",
    [{"time_window": timedelta(hours=-1)}, {"amount_tolerance": Decimal("-1")}],
)
def test_invalid_config_is_rejected(kwargs):
    with pytest.raises(ValueError):
        MatchConfig(**kwargs)


# -- ordering and consumption ---------------------------------------------


def test_every_record_is_used_at_most_once():
    report = reconcile(
        [
            mpesa(1, "100.00", receipt="SAF1AAA001", timestamp="2024-03-01T09:00:00"),
            mpesa(2, "100.00", party="254712345678", timestamp="2024-03-01T09:30:00"),
        ],
        [
            ledger(1, "100.00", receipt="SAF1AAA001", timestamp="2024-03-01T09:00:00"),
            ledger(2, "100.00", party="254712345678", timestamp="2024-03-01T09:35:00"),
        ],
    )

    used = [m.ledger.row for m in report.matches]
    assert sorted(used) == [1, 2]
    assert len(set(used)) == len(used)


def test_results_are_ordered_by_time_then_row():
    report = reconcile(
        [
            mpesa(5, "100.00", timestamp="2024-03-05T09:00:00"),
            mpesa(2, "200.00", timestamp="2024-03-01T09:00:00"),
        ],
        [],
    )

    assert [t.row for t in report.unmatched_statement] == [2, 5]


def test_empty_inputs_produce_a_balanced_report():
    report = reconcile([], [])

    assert report.is_balanced
    assert report.match_rate == 1.0
    assert report.statement_total == Decimal("0.00")
