# mpesa-recon

Reconcile an M-Pesa statement export against an internal ledger (orders,
invoices, payments — whatever your system of record calls them) and get back a
list of exactly what disagrees.

The engine answers four questions:

| Bucket | Meaning |
| --- | --- |
| **Matched** | The statement row and the ledger row are the same payment. |
| **Amount mismatches** | Same payment, different amount — the ledger says KES 1,250, M-Pesa says KES 1,200. |
| **Duplicate receipts** | The same receipt code appears twice in one file — usually a payment booked twice. |
| **Missing in ledger** | Money moved on M-Pesa with nothing recorded against it. |
| **Missing in statement** | The ledger expects money that never arrived, or arrived outside the statement period. |

## Install

```bash
pip install -e ".[dev]"
```

Python 3.10+. Runtime dependencies are `pandas` and `openpyxl` (for `.xlsx`
statements).

## Use it from the command line

```bash
mpesa-recon statement.csv ledger.csv
```

Try it against the bundled sample files, which are built to produce one of
every exception:

```bash
mpesa-recon examples/sample_mpesa_statement.csv examples/sample_ledger.csv
```

```
M-Pesa reconciliation
============================================================
Statement rows           9
Ledger rows              8
Matched                  6 (66.7%)
  by receipt code        4
  by heuristic           2
Amount mismatches        1
Duplicate receipts       2
Missing in ledger        2
Missing in statement     1
Skipped rows             1
------------------------------------------------------------
Statement total                  3950.00
Ledger total                    24600.00
Difference                      20650.00
============================================================

Amount mismatches (1)
------------------------------------------------------------
  mpesa_row=8 ledger_row=3 receipt=SAF1AAA002 mpesa_amount=1200.00
  ledger_amount=1250.00 amount_delta=50.00 party=254733111222 ...
```

Write the full breakdown to disk — one CSV per bucket plus a `summary.json`:

```bash
mpesa-recon statement.csv ledger.csv -o out/
```

Useful options:

| Option | Effect |
| --- | --- |
| `-o, --out-dir DIR` | Write `matched.csv`, `amount_mismatches.csv`, `duplicates.csv`, `missing_in_ledger.csv`, `missing_in_statement.csv`, `skipped_rows.csv` and `summary.json`. |
| `-f json` | Print the whole report as JSON instead of text. |
| `--window-hours H` | How far apart timestamps may be for a heuristic match (default 48). |
| `--tolerance AMOUNT` | Amount difference tolerated when pairing (default 0.00). |
| `--no-heuristics` | Match on exact receipt codes only. |
| `--signed` | Treat direction as significant, so a payment booked the wrong way round is a mismatch. |
| `--keep-non-settled` | Include failed/pending/cancelled rows instead of setting them aside. |
| `--map-statement FIELD=HEADER` | Force a column when the aliases miss it. Repeatable; `--map-ledger` too. |
| `--explain` | Show how every column was resolved before the report. |
| `--fail-on-exception` | Exit 1 if anything needs attention — for cron or CI. |

Exit codes: `0` clean, `1` exceptions found (with `--fail-on-exception`),
`2` the files could not be read.

## Use it as a library

```python
from mpesa_recon import load_statement, load_ledger, reconcile, MatchConfig
from datetime import timedelta
from decimal import Decimal

statement = load_statement("statement.xlsx")
ledger = load_ledger("orders.csv")

report = reconcile(
    statement.transactions,
    ledger.transactions,
    MatchConfig(time_window=timedelta(hours=24), amount_tolerance=Decimal("1.00")),
)

for match in report.amount_mismatches:
    print(match.mpesa.receipt, match.amount_delta)

for transaction in report.unmatched_statement:
    print("unrecorded:", transaction.row, transaction.amount, transaction.party)

print(report.summary())
```

## How matching works

Records are paired in three passes, each seeing only what the previous one left
behind. Every record is consumed at most once.

1. **Receipt code** (confidence 1.0) — exact match on the M-Pesa code, after
   normalising case and separators. If the ledger keeps the code in a generic
   "reference" column, a receipt-shaped value there is used too. A receipt match
   holds regardless of timestamps; the code is proof of identity.
2. **Payer + amount + time window** (0.8) — same phone number, same amount,
   timestamps within `--window-hours` (default 48, to cover settlement booked
   the next working day). Where several candidates qualify, the nearest in time
   wins.
3. **Amount + date, unambiguous only** (0.5) — same amount on the same calendar
   day, accepted *only* when the two records are each other's sole candidate.
   Two identical KES 1,000 payments on one day are left unmatched rather than
   paired arbitrarily, because a wrong pairing hides two real exceptions.

Passes 2 and 3 never pair records that name **different** phone numbers. A
missing number proves nothing; two different ones are evidence against.

Matches from passes 2 and 3 are listed separately in the report as "matched by
heuristic" so they can be eyeballed before being trusted. `--no-heuristics`
turns them off entirely.

A pair that agrees on identity but not on amount is reported as an **amount
mismatch**, not as two separate misses — that keeps a single KES 50 keying error
from looking like two unrelated problems.

### Amounts and direction

Amounts are signed: money in is positive, money out negative. M-Pesa's split
`Paid In` / `Withdrawn` columns are folded into one signed figure, and a
`Withdrawn` value already carrying a minus sign is not negated twice.

Because ledgers usually record every settlement as a positive number, amounts
are compared by magnitude by default. Pass `--signed` when direction matters and
a mirrored sign should count as a mismatch.

## Reading messy files

Neither side of a reconciliation has a stable schema, so the loader is
deliberately forgiving:

- **Formats** — `.csv`, `.tsv`, `.xlsx`, `.xlsm`, `.xls`.
- **Header detection** — statement exports open with metadata lines
  ("Customer Name:", "Statement Period:"); the real header row is located
  rather than assumed to be first.
- **Column aliases** — `Receipt No.`, `M-Pesa Code`, `Transaction ID` and
  friends all resolve to the same field. Exact alias matches win over partial
  ones. Override anything with `--map-statement` / `--map-ledger`.
- **Phone numbers** — `0712345678`, `+254712345678`, `254 712 345 678` and the
  `254712345678.0` that Excel leaves behind all normalise to `254712345678`.
  Paybill and till short codes are kept as-is.
- **Amounts** — thousand separators, `KES` prefixes and accounting negatives
  (`(500.00)`) are all understood.
- **Timestamps** — a dozen layouts, including `01/03/2024 2:23 PM` and
  `1-Mar-2024`.
- **Counterparties** — when there is no phone column, the number and name are
  pulled out of the `Details` text
  (`"Funds received from - 254712345678 JOHN KAMAU"`).

Nothing is dropped silently. Rows with no parsable amount, and rows marked
failed/pending/cancelled, are set aside and reported in `skipped_rows` with the
reason. Row numbers in every report refer to the physical line in the source
file, so an exception can be traced straight back.

## Tests

```bash
pytest
```

127 tests covering normalisation, loading, each matching pass, the report
totals and the CLI end to end.

## Project layout

```
src/mpesa_recon/
  normalize.py   value cleaning: phones, amounts, timestamps, receipt codes
  loaders.py     file reading, header detection, column resolution
  models.py      Transaction, Match, Duplicate
  matcher.py     the three matching passes
  report.py      totals, console rendering, CSV/JSON output
  cli.py         argument parsing and exit codes
examples/        sample statement and ledger with one of every exception
tests/
```

## Scope

This is the reconciliation engine only: files in, exceptions out. It does not
talk to the Safaricom Daraja API, and there is no web UI or database — the
report object and the CSV/JSON bundle are the interface for anything built on
top.
