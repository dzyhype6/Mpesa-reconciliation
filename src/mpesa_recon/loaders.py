"""Reading statement and ledger files into normalised :class:`Transaction`s.

Neither side of a reconciliation has a fixed schema in practice. Safaricom's
own exports differ between the portal CSV, the emailed statement and whatever a
PDF-to-CSV converter produced; internal ledgers are whatever the finance team
built. So columns are resolved by alias rather than by position, the header row
is located rather than assumed, and anything unusable is recorded instead of
being dropped quietly.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import pandas as pd

from .models import Source, Transaction
from .normalize import (
    clean_text,
    extract_counterparty,
    extract_msisdn,
    is_blank,
    normalize_header,
    normalize_msisdn,
    normalize_receipt,
    parse_amount,
    parse_timestamp,
)

#: Statuses that mean no money actually moved, so the row must not be matched.
NON_SETTLED_STATUSES = frozenset(
    {"failed", "cancelled", "canceled", "pending", "declined", "rejected", "expired"}
)

MPESA_ALIASES: Mapping[str, Sequence[str]] = {
    "receipt": (
        "receiptno", "receiptnumber", "receipt", "mpesareceipt", "mpesareceiptno",
        "mpesacode", "transactionid", "transactionreceipt", "confirmationcode", "code",
    ),
    "timestamp": (
        "completiontime", "completedtime", "transactiondate", "initiationtime",
        "datetime", "date", "time",
    ),
    "paid_in": ("paidin", "amountin", "moneyin", "credit", "creditamount"),
    "withdrawn": ("withdrawn", "amountout", "moneyout", "debit", "debitamount", "paidout"),
    "amount": ("amount", "transactionamount", "value"),
    "description": ("details", "description", "particulars", "narration", "transactiontype"),
    "party": (
        "otherpartyinfo", "phonenumber", "phone", "msisdn", "mobile", "mobilenumber",
        "customerphone", "senderphone", "partyb", "account", "accountnumber",
    ),
    "name": ("customername", "sendername", "othername", "name"),
    "status": ("transactionstatus", "status"),
}

LEDGER_ALIASES: Mapping[str, Sequence[str]] = {
    "receipt": (
        "mpesacode", "mpesareceipt", "mpesareceiptno", "mpesaref", "receiptno",
        "receipt", "transactioncode", "transactionid", "paymentreference", "paymentref",
        "code",
    ),
    "timestamp": (
        "paidat", "paymentdate", "transactiondate", "createdat", "datetime",
        "timestamp", "date",
    ),
    "amount": ("amount", "amountpaid", "paidamount", "amountkes", "total", "value"),
    "party": (
        "phonenumber", "phone", "msisdn", "mobile", "mobilenumber", "customerphone",
    ),
    "name": ("customername", "customer", "clientname", "client", "name"),
    "reference": (
        "reference", "orderid", "orderno", "ordernumber", "invoiceno", "invoicenumber",
        "invoice", "ref", "id",
    ),
    "description": ("description", "notes", "narration", "details", "memo"),
    "status": ("paymentstatus", "status"),
}

_ALIASES_BY_SOURCE: Mapping[Source, Mapping[str, Sequence[str]]] = {
    Source.MPESA: MPESA_ALIASES,
    Source.LEDGER: LEDGER_ALIASES,
}


class LoaderError(Exception):
    """Raised when a file cannot be read or has no usable columns."""


@dataclass(frozen=True)
class SkippedRow:
    """A row that could not be turned into a transaction."""

    source: Source
    row: int
    reason: str
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)

    def summary(self) -> dict[str, Any]:
        return {
            "source": self.source.value,
            "row": self.row,
            "reason": self.reason,
            **{f"col_{k}": v for k, v in self.raw.items() if not is_blank(v)},
        }


@dataclass
class LoadResult:
    """Everything read from one file, including what was left out and why."""

    source: Source
    path: Path
    transactions: list[Transaction]
    skipped: list[SkippedRow]
    column_map: dict[str, str]
    """Canonical field name -> the header it was resolved to."""

    def __len__(self) -> int:
        return len(self.transactions)


def _read_raw(path: Path) -> pd.DataFrame:
    """Read a file headerless, preserving the text of every cell."""
    suffix = path.suffix.lower()
    try:
        if suffix in {".xlsx", ".xlsm", ".xls"}:
            # Excel keeps real datetime/number types, which the normalisers
            # handle natively -- forcing strings here would lose precision.
            return pd.read_excel(path, header=None, dtype=object)
        separator = "\t" if suffix == ".tsv" else ","
        return pd.read_csv(
            path,
            header=None,
            sep=separator,
            dtype=str,
            keep_default_na=False,
            skipinitialspace=True,
            engine="python",
        )
    except FileNotFoundError as exc:
        raise LoaderError(f"file not found: {path}") from exc
    except Exception as exc:  # pandas raises a wide range of parser errors
        raise LoaderError(f"could not read {path}: {exc}") from exc


def _detect_header_row(raw: pd.DataFrame, known: set[str], max_scan: int = 25) -> int:
    """Find the row that carries column headers.

    Exports often start with a few metadata lines ("Statement for ...",
    "Period: ..."), so the first row is not reliably the header. The header is
    taken to be the earliest row matching the most known aliases.
    """
    best_row, best_score = 0, 0
    for position in range(min(max_scan, len(raw))):
        score = sum(
            1
            for value in raw.iloc[position]
            if not is_blank(value) and normalize_header(value) in known
        )
        if score > best_score:
            best_row, best_score = position, score
    return best_row if best_score >= 2 else 0


def _resolve_columns(
    headers: Sequence[str],
    aliases: Mapping[str, Sequence[str]],
    overrides: Mapping[str, str] | None,
) -> dict[str, int]:
    """Map canonical field names onto column indices."""
    normalized = [normalize_header(h) for h in headers]
    resolved: dict[str, int] = {}
    taken: set[int] = set()

    for field_name, header in (overrides or {}).items():
        wanted = normalize_header(header)
        for index, candidate in enumerate(normalized):
            if candidate == wanted:
                resolved[field_name] = index
                taken.add(index)
                break
        else:
            raise LoaderError(
                f"column {header!r} requested for {field_name!r} is not in the file; "
                f"available columns: {', '.join(str(h) for h in headers if h)}"
            )

    # Exact alias match first so a column named "phone" wins over "customerphone".
    for field_name, field_aliases in aliases.items():
        if field_name in resolved:
            continue
        for alias in field_aliases:
            for index, candidate in enumerate(normalized):
                if index not in taken and candidate == alias:
                    resolved[field_name] = index
                    taken.add(index)
                    break
            if field_name in resolved:
                break

    # Then a containment pass for headers like "M-Pesa Receipt No. (confirmation)".
    for field_name, field_aliases in aliases.items():
        if field_name in resolved:
            continue
        for alias in field_aliases:
            for index, candidate in enumerate(normalized):
                if index not in taken and candidate and alias in candidate:
                    resolved[field_name] = index
                    taken.add(index)
                    break
            if field_name in resolved:
                break

    return resolved


def _cell(row: Sequence[Any], index: int | None) -> Any:
    if index is None or index >= len(row):
        return None
    return row[index]


def _derive_amount(row: Sequence[Any], columns: Mapping[str, int]) -> Decimal | None:
    """Work out the signed amount for a row.

    M-Pesa statements split movement across ``Paid In`` and ``Withdrawn``
    columns; a single ``Amount`` column is used when present. Money in is
    positive, money out negative.
    """
    if "amount" in columns:
        amount = parse_amount(_cell(row, columns["amount"]))
        if amount is not None:
            return amount

    paid_in = parse_amount(_cell(row, columns.get("paid_in")))
    withdrawn = parse_amount(_cell(row, columns.get("withdrawn")))
    if paid_in is None and withdrawn is None:
        return None

    total = Decimal("0.00")
    if paid_in is not None:
        total += paid_in
    if withdrawn is not None:
        # Exports are inconsistent about whether withdrawals carry the sign.
        total -= abs(withdrawn)
    return total


def load_transactions(
    path: str | Path,
    source: Source,
    *,
    column_overrides: Mapping[str, str] | None = None,
    drop_non_settled: bool = True,
) -> LoadResult:
    """Read one file into normalised transactions.

    Args:
        path: CSV, TSV or Excel file to read.
        source: Which side of the reconciliation this file represents.
        column_overrides: Canonical field -> exact header, for files whose
            column names the aliases do not cover.
        drop_non_settled: Exclude rows whose status column marks them failed,
            pending or cancelled. They are reported as skipped rows.
    """
    path = Path(path)
    aliases = _ALIASES_BY_SOURCE[source]
    raw = _read_raw(path)
    if raw.empty:
        return LoadResult(source, path, [], [], {})

    known = {alias for field_aliases in aliases.values() for alias in field_aliases}
    header_row = _detect_header_row(raw, known)
    headers = [
        clean_text(value) or f"column_{index + 1}"
        for index, value in enumerate(raw.iloc[header_row])
    ]
    columns = _resolve_columns(headers, aliases, column_overrides)

    has_amount_source = any(key in columns for key in ("amount", "paid_in", "withdrawn"))
    if not has_amount_source:
        raise LoaderError(
            f"no amount column found in {path}; looked for "
            f"{', '.join(sorted(set(aliases.get('amount', ())) | {'paid in', 'withdrawn'}))}. "
            f"Found columns: {', '.join(h for h in headers if h)}"
        )

    transactions: list[Transaction] = []
    skipped: list[SkippedRow] = []

    for position in range(header_row + 1, len(raw)):
        values = list(raw.iloc[position])
        row_number = position + 1  # 1-based physical row, matching the file
        if all(is_blank(value) for value in values):
            continue

        raw_map = {
            header: values[index] for index, header in enumerate(headers) if index < len(values)
        }

        status = clean_text(_cell(values, columns.get("status")))
        if drop_non_settled and status and status.lower() in NON_SETTLED_STATUSES:
            skipped.append(SkippedRow(source, row_number, f"status={status}", raw_map))
            continue

        amount = _derive_amount(values, columns)
        if amount is None:
            skipped.append(SkippedRow(source, row_number, "no parsable amount", raw_map))
            continue

        description = clean_text(_cell(values, columns.get("description")))
        party = normalize_msisdn(_cell(values, columns.get("party")))
        if party is None:
            party = extract_msisdn(description)
        name = clean_text(_cell(values, columns.get("name")))
        if name is None:
            name = extract_counterparty(description)

        transactions.append(
            Transaction(
                source=source,
                row=row_number,
                amount=amount,
                receipt=normalize_receipt(_cell(values, columns.get("receipt"))),
                party=party,
                name=name,
                timestamp=parse_timestamp(_cell(values, columns.get("timestamp"))),
                description=description,
                reference=clean_text(_cell(values, columns.get("reference"))),
                raw=raw_map,
            )
        )

    return LoadResult(
        source=source,
        path=path,
        transactions=transactions,
        skipped=skipped,
        column_map={name: headers[index] for name, index in sorted(columns.items())},
    )


def load_statement(path: str | Path, **kwargs: Any) -> LoadResult:
    """Read an M-Pesa statement export."""
    return load_transactions(path, Source.MPESA, **kwargs)


def load_ledger(path: str | Path, **kwargs: Any) -> LoadResult:
    """Read an internal ledger export."""
    return load_transactions(path, Source.LEDGER, **kwargs)


def describe_columns(results: Iterable[LoadResult]) -> str:
    """Human-readable summary of how columns were resolved, for `--explain`."""
    lines = []
    for result in results:
        lines.append(f"{result.source.value}: {result.path}")
        if not result.column_map:
            lines.append("  (no columns resolved)")
        for field_name, header in result.column_map.items():
            lines.append(f"  {field_name:<12} <- {header}")
    return "\n".join(lines)
