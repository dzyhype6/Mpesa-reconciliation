"""The matching engine.

Records are paired in descending order of confidence: an exact receipt code is
proof, a same-amount payment from the same phone within a time window is very
likely, and a same-amount payment on the same day is a hint worth surfacing but
not trusting blindly. Each pass only sees what earlier passes left behind, and
every record is consumed at most once.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Iterable, Sequence

from .models import Duplicate, Match, MatchRule, Transaction
from .normalize import looks_like_receipt, normalize_receipt
from .report import ReconciliationReport

#: Sort key for records with no timestamp, so ordering stays deterministic.
_EPOCH = datetime.min


@dataclass(frozen=True)
class MatchConfig:
    """Tunables for the matching passes."""

    time_window: timedelta = timedelta(hours=48)
    """How far apart the statement and ledger timestamps may be for a
    heuristic match. Covers settlement recorded the next working day."""

    amount_tolerance: Decimal = Decimal("0.00")
    """Absolute amount difference tolerated when pairing. Amount differences
    within tolerance still match; the delta is reported either way."""

    match_signed: bool = False
    """Compare signed amounts instead of magnitudes. Off by default because
    ledgers usually record settlements as positive while statements sign
    money-out negative."""

    enable_heuristics: bool = True
    """When off, only exact receipt matches are made."""

    def __post_init__(self) -> None:
        if self.time_window < timedelta(0):
            raise ValueError("time_window must not be negative")
        if self.amount_tolerance < 0:
            raise ValueError("amount_tolerance must not be negative")


def _comparable_amount(transaction: Transaction, config: MatchConfig) -> Decimal:
    return transaction.amount if config.match_signed else abs(transaction.amount)


def _receipt_of(transaction: Transaction) -> str | None:
    """The receipt code for a record, falling back to a receipt-shaped reference.

    Ledgers frequently store the M-Pesa code in a generic "reference" or
    "payment ref" column alongside their own order number.
    """
    if transaction.receipt:
        return transaction.receipt
    candidate = normalize_receipt(transaction.reference)
    return candidate if looks_like_receipt(candidate) else None


def _sort_key(transaction: Transaction) -> tuple[datetime, int]:
    return (transaction.timestamp or _EPOCH, transaction.row)


def _parties_conflict(left: Transaction, right: Transaction) -> bool:
    """Whether two records name different counterparties.

    A missing phone number on one side proves nothing, but two *different*
    numbers are evidence against the records being the same payment.
    """
    return bool(left.party and right.party and left.party != right.party)


def split_duplicates(
    transactions: Iterable[Transaction],
) -> tuple[list[Transaction], list[Duplicate]]:
    """Separate repeated receipt codes from the records to be matched.

    The earliest row for a receipt is kept; later ones are flagged. Records
    without a receipt code cannot be checked this way and are always kept.
    """
    unique: list[Transaction] = []
    duplicates: list[Duplicate] = []
    first_seen: dict[str, int] = {}

    for transaction in sorted(transactions, key=lambda t: t.row):
        receipt = _receipt_of(transaction)
        if receipt is None:
            unique.append(transaction)
            continue
        if receipt in first_seen:
            duplicates.append(Duplicate(transaction, first_seen[receipt]))
            continue
        first_seen[receipt] = transaction.row
        unique.append(transaction)

    return unique, duplicates


def _match_by_receipt(
    statement: Sequence[Transaction],
    ledger: Sequence[Transaction],
    config: MatchConfig,
) -> tuple[list[Match], list[Transaction], list[Transaction]]:
    """Pass 1: exact receipt code equality."""
    ledger_by_receipt: dict[str, Transaction] = {}
    for transaction in ledger:
        receipt = _receipt_of(transaction)
        if receipt is not None:
            ledger_by_receipt.setdefault(receipt, transaction)

    matches: list[Match] = []
    consumed: set[tuple[str, int]] = set()
    remaining_statement: list[Transaction] = []

    for transaction in statement:
        receipt = _receipt_of(transaction)
        counterpart = ledger_by_receipt.get(receipt) if receipt else None
        if counterpart is None:
            remaining_statement.append(transaction)
            continue
        matches.append(
            Match(transaction, counterpart, MatchRule.RECEIPT, config.match_signed)
        )
        consumed.add(counterpart.key)

    remaining_ledger = [t for t in ledger if t.key not in consumed]
    return matches, remaining_statement, remaining_ledger


def _match_by_party_window(
    statement: Sequence[Transaction],
    ledger: Sequence[Transaction],
    config: MatchConfig,
) -> tuple[list[Match], list[Transaction], list[Transaction]]:
    """Pass 2: same payer, same amount, timestamps within the window."""
    by_party: dict[str, list[Transaction]] = defaultdict(list)
    for transaction in ledger:
        if transaction.party and transaction.timestamp is not None:
            by_party[transaction.party].append(transaction)

    matches: list[Match] = []
    consumed: set[tuple[str, int]] = set()
    remaining_statement: list[Transaction] = []

    for transaction in sorted(statement, key=_sort_key):
        if not transaction.party or transaction.timestamp is None:
            remaining_statement.append(transaction)
            continue

        amount = _comparable_amount(transaction, config)
        best: Transaction | None = None
        best_score: tuple[Decimal, float, int] | None = None

        for candidate in by_party.get(transaction.party, ()):
            if candidate.key in consumed:
                continue
            amount_delta = abs(_comparable_amount(candidate, config) - amount)
            if amount_delta > config.amount_tolerance:
                continue
            time_delta = abs(candidate.timestamp - transaction.timestamp)
            if time_delta > config.time_window:
                continue
            score = (amount_delta, time_delta.total_seconds(), candidate.row)
            if best_score is None or score < best_score:
                best, best_score = candidate, score

        if best is None:
            remaining_statement.append(transaction)
            continue
        matches.append(
            Match(
                transaction, best, MatchRule.AMOUNT_PARTY_WINDOW, config.match_signed
            )
        )
        consumed.add(best.key)

    remaining_ledger = [t for t in ledger if t.key not in consumed]
    return matches, remaining_statement, remaining_ledger


def _day(transaction: Transaction) -> date | None:
    return transaction.timestamp.date() if transaction.timestamp else None


def _match_by_amount_date(
    statement: Sequence[Transaction],
    ledger: Sequence[Transaction],
    config: MatchConfig,
) -> tuple[list[Match], list[Transaction], list[Transaction]]:
    """Pass 3: same amount on the same day, but only when unambiguous.

    A pair is accepted only if it is the sole candidate for each other. Two
    identical KES 1,000 payments on the same day stay unmatched rather than
    being paired arbitrarily -- a wrong pairing hides two real exceptions.
    Records naming different counterparties are never paired here; this pass
    ignores the payer, it does not overrule it.
    """
    ledger_by_day: dict[date, list[Transaction]] = defaultdict(list)
    for transaction in ledger:
        day = _day(transaction)
        if day is not None:
            ledger_by_day[day].append(transaction)

    # Candidate ledger rows per statement row, and the reverse count.
    candidates: dict[tuple[str, int], list[Transaction]] = {}
    suitors: dict[tuple[str, int], int] = defaultdict(int)

    for transaction in statement:
        day = _day(transaction)
        if day is None:
            continue
        amount = _comparable_amount(transaction, config)
        found = [
            candidate
            for candidate in ledger_by_day.get(day, ())
            if abs(_comparable_amount(candidate, config) - amount) <= config.amount_tolerance
            and not _parties_conflict(transaction, candidate)
        ]
        if found:
            candidates[transaction.key] = found
            for candidate in found:
                suitors[candidate.key] += 1

    matches: list[Match] = []
    consumed: set[tuple[str, int]] = set()
    remaining_statement: list[Transaction] = []

    for transaction in sorted(statement, key=_sort_key):
        found = candidates.get(transaction.key, [])
        if len(found) != 1 or suitors[found[0].key] != 1:
            remaining_statement.append(transaction)
            continue
        matches.append(
            Match(
                transaction, found[0], MatchRule.AMOUNT_DATE_UNIQUE, config.match_signed
            )
        )
        consumed.add(found[0].key)

    remaining_ledger = [t for t in ledger if t.key not in consumed]
    return matches, remaining_statement, remaining_ledger


def reconcile(
    statement: Iterable[Transaction],
    ledger: Iterable[Transaction],
    config: MatchConfig | None = None,
) -> ReconciliationReport:
    """Reconcile a statement against a ledger.

    Returns a report holding matched pairs (including those that agree on
    identity but not on amount), duplicate receipts on either side, and the
    records left over on each side.
    """
    config = config or MatchConfig()
    statement_records, statement_duplicates = split_duplicates(statement)
    ledger_records, ledger_duplicates = split_duplicates(ledger)

    matches, statement_records, ledger_records = _match_by_receipt(
        statement_records, ledger_records, config
    )

    if config.enable_heuristics:
        for pass_fn in (_match_by_party_window, _match_by_amount_date):
            new_matches, statement_records, ledger_records = pass_fn(
                statement_records, ledger_records, config
            )
            matches.extend(new_matches)

    return ReconciliationReport(
        matches=sorted(matches, key=lambda m: _sort_key(m.mpesa)),
        duplicates=sorted(
            statement_duplicates + ledger_duplicates,
            key=lambda d: (d.transaction.source.value, d.transaction.row),
        ),
        unmatched_statement=sorted(statement_records, key=_sort_key),
        unmatched_ledger=sorted(ledger_records, key=_sort_key),
        config=config,
    )
