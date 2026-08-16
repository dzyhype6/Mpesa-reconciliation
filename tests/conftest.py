"""Shared fixtures and builders."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest

from mpesa_recon.models import Source, Transaction

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def make_tx(
    source: Source,
    row: int,
    amount: str,
    *,
    receipt: str | None = None,
    party: str | None = None,
    timestamp: str | None = None,
    reference: str | None = None,
    name: str | None = None,
) -> Transaction:
    """Build a transaction without going through a file."""
    return Transaction(
        source=source,
        row=row,
        amount=Decimal(amount),
        receipt=receipt,
        party=party,
        name=name,
        timestamp=datetime.fromisoformat(timestamp) if timestamp else None,
        reference=reference,
    )


def mpesa(row: int, amount: str, **kwargs) -> Transaction:
    return make_tx(Source.MPESA, row, amount, **kwargs)


def ledger(row: int, amount: str, **kwargs) -> Transaction:
    return make_tx(Source.LEDGER, row, amount, **kwargs)


@pytest.fixture
def statement_path() -> Path:
    return EXAMPLES / "sample_mpesa_statement.csv"


@pytest.fixture
def ledger_path() -> Path:
    return EXAMPLES / "sample_ledger.csv"


@pytest.fixture
def write_csv(tmp_path: Path):
    """Write a CSV from raw text and return its path."""

    def _write(name: str, content: str) -> Path:
        path = tmp_path / name
        path.write_text(content.strip() + "\n", encoding="utf-8")
        return path

    return _write
