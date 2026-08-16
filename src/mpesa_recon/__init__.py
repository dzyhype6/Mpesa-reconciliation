"""Reconcile M-Pesa statement exports against an internal ledger.

Typical use::

    from mpesa_recon import load_statement, load_ledger, reconcile

    statement = load_statement("statement.csv")
    ledger = load_ledger("orders.csv")
    report = reconcile(statement.transactions, ledger.transactions)
    print(report.render_text())
"""

from .loaders import (
    LoaderError,
    LoadResult,
    SkippedRow,
    load_ledger,
    load_statement,
    load_transactions,
)
from .matcher import MatchConfig, reconcile, split_duplicates
from .models import Duplicate, Match, MatchRule, Source, Transaction
from .report import ReconciliationReport

__version__ = "0.1.0"

__all__ = [
    "Duplicate",
    "LoadResult",
    "LoaderError",
    "Match",
    "MatchConfig",
    "MatchRule",
    "ReconciliationReport",
    "SkippedRow",
    "Source",
    "Transaction",
    "load_ledger",
    "load_statement",
    "load_transactions",
    "reconcile",
    "split_duplicates",
]
