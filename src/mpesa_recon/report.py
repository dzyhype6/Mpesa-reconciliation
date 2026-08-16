"""Reconciliation results: totals, console rendering and file output."""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable, Sequence

from .models import Duplicate, Match, MatchRule, Transaction

if TYPE_CHECKING:  # avoids a cycle: matcher imports this module
    from .loaders import SkippedRow
    from .matcher import MatchConfig

ZERO = Decimal("0.00")


def _total(transactions: Iterable[Transaction]) -> Decimal:
    return sum((t.amount for t in transactions), ZERO)


@dataclass
class ReconciliationReport:
    """The outcome of a reconciliation run."""

    matches: list[Match]
    duplicates: list[Duplicate]
    unmatched_statement: list[Transaction]
    """On the M-Pesa statement with no ledger entry -- money received but not
    recorded, or recorded under a code we could not tie back."""

    unmatched_ledger: list[Transaction]
    """In the ledger with no statement entry -- expected money that never
    arrived, or arrived outside the statement period."""

    config: "MatchConfig | None" = None
    skipped: list["SkippedRow"] = field(default_factory=list)
    """Rows the loaders could not use (unparsable amounts, failed payments)."""

    column_maps: dict[str, dict[str, str]] = field(default_factory=dict)

    # -- derived views -----------------------------------------------------

    @property
    def clean_matches(self) -> list[Match]:
        """Pairs that agree on identity and amount."""
        return [m for m in self.matches if not m.is_amount_mismatch]

    @property
    def amount_mismatches(self) -> list[Match]:
        """Pairs that agree on identity but disagree on amount."""
        return [m for m in self.matches if m.is_amount_mismatch]

    @property
    def heuristic_matches(self) -> list[Match]:
        """Pairs made without a receipt code -- worth an operator's eye."""
        return [m for m in self.matches if m.rule is not MatchRule.RECEIPT]

    @property
    def statement_count(self) -> int:
        return (
            len(self.matches)
            + len(self.unmatched_statement)
            + sum(1 for d in self.duplicates if d.transaction.source.value == "mpesa")
        )

    @property
    def ledger_count(self) -> int:
        return (
            len(self.matches)
            + len(self.unmatched_ledger)
            + sum(1 for d in self.duplicates if d.transaction.source.value == "ledger")
        )

    @property
    def statement_total(self) -> Decimal:
        return _total(m.mpesa for m in self.matches) + _total(self.unmatched_statement)

    @property
    def ledger_total(self) -> Decimal:
        return _total(m.ledger for m in self.matches) + _total(self.unmatched_ledger)

    @property
    def exception_count(self) -> int:
        """Everything an operator has to look at."""
        return (
            len(self.amount_mismatches)
            + len(self.duplicates)
            + len(self.unmatched_statement)
            + len(self.unmatched_ledger)
        )

    @property
    def is_balanced(self) -> bool:
        return self.exception_count == 0

    @property
    def match_rate(self) -> float:
        """Share of statement rows that found a counterpart, 0-1."""
        if self.statement_count == 0:
            return 1.0
        return len(self.matches) / self.statement_count

    # -- serialisation -----------------------------------------------------

    def summary(self) -> dict[str, Any]:
        return {
            "statement_rows": self.statement_count,
            "ledger_rows": self.ledger_count,
            "matched": len(self.matches),
            "matched_exact_amount": len(self.clean_matches),
            "matched_by_receipt": len(self.matches) - len(self.heuristic_matches),
            "matched_by_heuristic": len(self.heuristic_matches),
            "amount_mismatches": len(self.amount_mismatches),
            "duplicates": len(self.duplicates),
            "missing_in_ledger": len(self.unmatched_statement),
            "missing_in_statement": len(self.unmatched_ledger),
            "skipped_rows": len(self.skipped),
            "exceptions": self.exception_count,
            "match_rate": round(self.match_rate, 4),
            "statement_total": f"{self.statement_total:.2f}",
            "ledger_total": f"{self.ledger_total:.2f}",
            "difference": f"{self.ledger_total - self.statement_total:.2f}",
            "missing_in_ledger_total": f"{_total(self.unmatched_statement):.2f}",
            "missing_in_statement_total": f"{_total(self.unmatched_ledger):.2f}",
            "balanced": self.is_balanced,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "summary": self.summary(),
            "columns": self.column_maps,
            "matched": [m.summary() for m in self.clean_matches],
            "amount_mismatches": [m.summary() for m in self.amount_mismatches],
            "duplicates": [d.summary() for d in self.duplicates],
            "missing_in_ledger": [t.summary() for t in self.unmatched_statement],
            "missing_in_statement": [t.summary() for t in self.unmatched_ledger],
            "skipped_rows": [s.summary() for s in self.skipped],
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, default=str)

    # -- rendering ---------------------------------------------------------

    def render_text(self, limit: int = 10) -> str:
        """Console report: the totals, then a sample of each exception bucket."""
        summary = self.summary()
        lines = ["M-Pesa reconciliation", "=" * 60]

        rows = [
            ("Statement rows", summary["statement_rows"]),
            ("Ledger rows", summary["ledger_rows"]),
            ("Matched", f"{summary['matched']} ({summary['match_rate'] * 100:.1f}%)"),
            ("  by receipt code", summary["matched_by_receipt"]),
            ("  by heuristic", summary["matched_by_heuristic"]),
            ("Amount mismatches", summary["amount_mismatches"]),
            ("Duplicate receipts", summary["duplicates"]),
            ("Missing in ledger", summary["missing_in_ledger"]),
            ("Missing in statement", summary["missing_in_statement"]),
            ("Skipped rows", summary["skipped_rows"]),
        ]
        for label, value in rows:
            lines.append(f"{label:<24} {value}")

        lines += [
            "-" * 60,
            f"{'Statement total':<24} {summary['statement_total']:>15}",
            f"{'Ledger total':<24} {summary['ledger_total']:>15}",
            f"{'Difference':<24} {summary['difference']:>15}",
            "=" * 60,
        ]

        buckets: Sequence[tuple[str, list[dict[str, Any]]]] = (
            ("Amount mismatches", [m.summary() for m in self.amount_mismatches]),
            ("Duplicate receipts", [d.summary() for d in self.duplicates]),
            ("Missing in ledger", [t.summary() for t in self.unmatched_statement]),
            ("Missing in statement", [t.summary() for t in self.unmatched_ledger]),
            ("Matched by heuristic", [m.summary() for m in self.heuristic_matches]),
            ("Skipped rows", [s.summary() for s in self.skipped]),
        )
        for title, entries in buckets:
            if not entries:
                continue
            lines += ["", f"{title} ({len(entries)})", "-" * 60]
            for entry in entries[:limit]:
                lines.append("  " + _one_line(entry))
            if len(entries) > limit:
                lines.append(f"  ... {len(entries) - limit} more")

        if self.is_balanced:
            lines += ["", "No exceptions: statement and ledger agree."]
        return "\n".join(lines)

    # -- file output -------------------------------------------------------

    def write_files(self, out_dir: str | Path) -> list[Path]:
        """Write one CSV per bucket plus ``summary.json``.

        A bucket with no rows still gets a (header-only) file so downstream
        automation can rely on the paths existing.
        """
        directory = Path(out_dir)
        directory.mkdir(parents=True, exist_ok=True)
        written: list[Path] = []

        bundle = {
            "matched.csv": [m.summary() for m in self.clean_matches],
            "amount_mismatches.csv": [m.summary() for m in self.amount_mismatches],
            "duplicates.csv": [d.summary() for d in self.duplicates],
            "missing_in_ledger.csv": [t.summary() for t in self.unmatched_statement],
            "missing_in_statement.csv": [t.summary() for t in self.unmatched_ledger],
            "skipped_rows.csv": [s.summary() for s in self.skipped],
        }
        for filename, entries in bundle.items():
            path = directory / filename
            _write_csv(path, entries)
            written.append(path)

        summary_path = directory / "summary.json"
        summary_path.write_text(self.to_json(), encoding="utf-8")
        written.append(summary_path)
        return written


def _one_line(entry: dict[str, Any]) -> str:
    """Compact single-line view of a bucket row for the console report."""
    interesting = (
        "row", "mpesa_row", "ledger_row", "receipt", "amount", "mpesa_amount",
        "ledger_amount", "amount_delta", "timestamp", "mpesa_timestamp", "party",
        "name", "reference", "rule", "first_seen_row", "reason", "source",
    )
    parts = [
        f"{key}={entry[key]}"
        for key in interesting
        if key in entry and entry[key] not in ("", None)
    ]
    return " ".join(parts)


def _write_csv(path: Path, entries: Sequence[dict[str, Any]]) -> None:
    fieldnames: list[str] = []
    for entry in entries:
        for key in entry:
            if key not in fieldnames:
                fieldnames.append(key)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames or ["(empty)"])
        writer.writeheader()
        for entry in entries:
            writer.writerow(entry)
