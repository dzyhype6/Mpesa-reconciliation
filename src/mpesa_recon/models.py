"""Core data structures shared by the loaders, matcher and reporter."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Mapping


class Source(str, Enum):
    """Which side of the reconciliation a record came from."""

    MPESA = "mpesa"
    LEDGER = "ledger"


class MatchRule(str, Enum):
    """How a pair was matched, in descending order of confidence."""

    RECEIPT = "receipt"
    AMOUNT_PARTY_WINDOW = "amount_party_window"
    AMOUNT_DATE_UNIQUE = "amount_date_unique"


#: Confidence attached to each rule, surfaced in the report so an operator can
#: triage heuristic matches before trusting them.
RULE_CONFIDENCE: Mapping[MatchRule, float] = {
    MatchRule.RECEIPT: 1.0,
    MatchRule.AMOUNT_PARTY_WINDOW: 0.8,
    MatchRule.AMOUNT_DATE_UNIQUE: 0.5,
}


@dataclass(frozen=True)
class Transaction:
    """A single normalised row from either source."""

    source: Source
    row: int
    """1-based row number in the source file, for pointing an operator at it."""

    amount: Decimal
    receipt: str | None = None
    party: str | None = None
    name: str | None = None
    timestamp: datetime | None = None
    description: str | None = None
    reference: str | None = None
    """Internal identifier (order/invoice number) on the ledger side."""

    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @property
    def key(self) -> tuple[str, int]:
        """Stable identity for de-duplicating and ordering."""
        return (self.source.value, self.row)

    def summary(self) -> dict[str, Any]:
        """Flat, serialisable view used by the CSV and JSON writers."""
        return {
            "source": self.source.value,
            "row": self.row,
            "receipt": self.receipt or "",
            "amount": f"{self.amount:.2f}",
            "party": self.party or "",
            "name": self.name or "",
            "timestamp": self.timestamp.isoformat(sep=" ") if self.timestamp else "",
            "reference": self.reference or "",
            "description": self.description or "",
        }


@dataclass(frozen=True)
class Match:
    """A statement row paired with a ledger row."""

    mpesa: Transaction
    ledger: Transaction
    rule: MatchRule
    signed: bool = False
    """Whether direction matters, mirroring ``MatchConfig.match_signed``."""

    @property
    def confidence(self) -> float:
        return RULE_CONFIDENCE[self.rule]

    @property
    def amount_delta(self) -> Decimal:
        """Ledger amount minus statement amount.

        Ledgers commonly record every settlement as a positive figure while the
        statement signs money-out negative, so by default the comparison is on
        magnitudes and a non-zero delta means a genuine disagreement about how
        much moved. Under ``signed`` the direction counts too, so a payment
        booked the wrong way round shows up as a mismatch.
        """
        if self.signed:
            return self.ledger.amount - self.mpesa.amount
        return abs(self.ledger.amount) - abs(self.mpesa.amount)

    @property
    def is_amount_mismatch(self) -> bool:
        return self.amount_delta != 0

    @property
    def time_delta_seconds(self) -> float | None:
        if self.mpesa.timestamp is None or self.ledger.timestamp is None:
            return None
        return abs((self.ledger.timestamp - self.mpesa.timestamp).total_seconds())

    def summary(self) -> dict[str, Any]:
        return {
            "receipt": self.mpesa.receipt or self.ledger.receipt or "",
            "rule": self.rule.value,
            "confidence": f"{self.confidence:.2f}",
            "mpesa_row": self.mpesa.row,
            "ledger_row": self.ledger.row,
            "mpesa_amount": f"{self.mpesa.amount:.2f}",
            "ledger_amount": f"{self.ledger.amount:.2f}",
            "amount_delta": f"{self.amount_delta:.2f}",
            "mpesa_timestamp": (
                self.mpesa.timestamp.isoformat(sep=" ") if self.mpesa.timestamp else ""
            ),
            "ledger_timestamp": (
                self.ledger.timestamp.isoformat(sep=" ") if self.ledger.timestamp else ""
            ),
            "reference": self.ledger.reference or "",
            "party": self.mpesa.party or self.ledger.party or "",
            "name": self.mpesa.name or self.ledger.name or "",
        }


@dataclass(frozen=True)
class Duplicate:
    """A record whose receipt code already appeared earlier in the same file."""

    transaction: Transaction
    first_seen_row: int

    def summary(self) -> dict[str, Any]:
        data = self.transaction.summary()
        data["first_seen_row"] = self.first_seen_row
        return data
