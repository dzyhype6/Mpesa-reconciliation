"""Command line entry point: ``mpesa-recon statement.csv ledger.csv``."""

from __future__ import annotations

import argparse
import sys
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Sequence

from .loaders import LoaderError, describe_columns, load_ledger, load_statement
from .matcher import MatchConfig, reconcile
from .report import ReconciliationReport

EXIT_OK = 0
EXIT_EXCEPTIONS = 1
EXIT_ERROR = 2


def _column_overrides(pairs: Sequence[str] | None) -> dict[str, str]:
    """Parse repeated ``field=Header`` options into a mapping."""
    overrides: dict[str, str] = {}
    for pair in pairs or ():
        field_name, separator, header = pair.partition("=")
        if not separator or not field_name.strip() or not header.strip():
            raise argparse.ArgumentTypeError(
                f"column mapping must look like field=Header, got {pair!r}"
            )
        overrides[field_name.strip()] = header.strip()
    return overrides


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mpesa-recon",
        description=(
            "Reconcile an M-Pesa statement export against an internal ledger and "
            "report matches, amount mismatches, duplicates and missing records."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Exit codes: 0 success, 1 exceptions found (with --fail-on-exception), "
            "2 the files could not be read.\n\n"
            "Example:\n"
            "  mpesa-recon statement.csv ledger.csv -o out/ --window-hours 24\n"
            "  mpesa-recon statement.xlsx ledger.csv --map-ledger receipt='Payment Ref'"
        ),
    )
    parser.add_argument("statement", help="M-Pesa statement export (CSV, TSV or Excel)")
    parser.add_argument("ledger", help="internal ledger export (CSV, TSV or Excel)")
    parser.add_argument(
        "-o", "--out-dir", metavar="DIR",
        help="write per-bucket CSVs and summary.json to this directory",
    )
    parser.add_argument(
        "-f", "--format", choices=("text", "json"), default="text",
        help="format for the report printed to stdout (default: text)",
    )
    parser.add_argument(
        "--window-hours", type=float, default=48.0, metavar="H",
        help="max hours between statement and ledger timestamps for a heuristic "
             "match (default: 48)",
    )
    parser.add_argument(
        "--tolerance", default="0.00", metavar="AMOUNT",
        help="amount difference tolerated when pairing records (default: 0.00)",
    )
    parser.add_argument(
        "--no-heuristics", action="store_true",
        help="only match on exact receipt codes",
    )
    parser.add_argument(
        "--signed", action="store_true",
        help="compare signed amounts instead of magnitudes",
    )
    parser.add_argument(
        "--keep-non-settled", action="store_true",
        help="include failed, pending and cancelled rows in matching",
    )
    parser.add_argument(
        "--map-statement", action="append", metavar="FIELD=HEADER", default=[],
        help="force a statement column, e.g. --map-statement receipt='Receipt No.' "
             "(repeatable)",
    )
    parser.add_argument(
        "--map-ledger", action="append", metavar="FIELD=HEADER", default=[],
        help="force a ledger column (repeatable)",
    )
    parser.add_argument(
        "--limit", type=int, default=10, metavar="N",
        help="rows shown per bucket in the text report (default: 10)",
    )
    parser.add_argument(
        "--explain", action="store_true",
        help="print how each column was resolved before the report",
    )
    parser.add_argument(
        "--fail-on-exception", action="store_true",
        help="exit 1 when any exception is found, for use in CI or a cron job",
    )
    return parser


def run(args: argparse.Namespace) -> tuple[ReconciliationReport, str]:
    """Load, reconcile and render. Raises :class:`LoaderError` on bad input."""
    try:
        tolerance = Decimal(str(args.tolerance))
    except InvalidOperation as exc:
        raise LoaderError(f"invalid --tolerance value: {args.tolerance!r}") from exc
    if tolerance < 0:
        raise LoaderError("--tolerance must not be negative")
    if args.window_hours < 0:
        raise LoaderError("--window-hours must not be negative")

    drop_non_settled = not args.keep_non_settled
    statement = load_statement(
        args.statement,
        column_overrides=_column_overrides(args.map_statement),
        drop_non_settled=drop_non_settled,
    )
    ledger = load_ledger(
        args.ledger,
        column_overrides=_column_overrides(args.map_ledger),
        drop_non_settled=drop_non_settled,
    )

    config = MatchConfig(
        time_window=timedelta(hours=args.window_hours),
        amount_tolerance=tolerance,
        match_signed=args.signed,
        enable_heuristics=not args.no_heuristics,
    )
    report = reconcile(statement.transactions, ledger.transactions, config)
    report.skipped = statement.skipped + ledger.skipped
    report.column_maps = {
        "statement": statement.column_map,
        "ledger": ledger.column_map,
    }

    prefix = describe_columns([statement, ledger]) + "\n\n" if args.explain else ""
    if args.format == "json":
        return report, report.to_json()
    return report, prefix + report.render_text(limit=args.limit)


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report, rendered = run(args)
    except (LoaderError, argparse.ArgumentTypeError) as exc:
        print(f"mpesa-recon: {exc}", file=sys.stderr)
        return EXIT_ERROR

    print(rendered)

    if args.out_dir:
        written = report.write_files(args.out_dir)
        print(
            f"\nWrote {len(written)} files to {Path(args.out_dir).resolve()}",
            file=sys.stderr,
        )

    if args.fail_on_exception and not report.is_balanced:
        return EXIT_EXCEPTIONS
    return EXIT_OK


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
