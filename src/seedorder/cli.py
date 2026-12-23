"""seedorder command line interface."""
from __future__ import annotations

import argparse
import json
import sys

from . import __version__
from .core import SchemaError, check


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="seedorder",
        description=(
            "Validate CSV/JSON seed data against a declared schema "
            "(primary keys, foreign keys, unique, required, enum, types) "
            "and print a safe row-level insert order. Read-only, offline."
        ),
    )
    parser.add_argument("--version", action="version",
                        version=f"seedorder {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    chk = sub.add_parser("check", help="validate seed data and compute order")
    chk.add_argument("schema", help="path to schema JSON file")
    chk.add_argument("--format", choices=("text", "json"), default="text")
    chk.add_argument("--order", action="store_true",
                     help="also print the row-level insert order (text format)")
    chk.add_argument("--strict", action="store_true",
                     help="warnings also fail (exit 1)")
    chk.add_argument("--allow-outside", action="store_true",
                     help="allow data files outside the schema directory")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = check(args.schema, allow_outside=args.allow_outside)
    except SchemaError as exc:
        print(f"seedorder: {exc}", file=sys.stderr)
        return 2

    if args.format == "json":
        print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    else:
        total = sum(report.counts.values())
        for finding in report.findings:
            where = finding.table or "-"
            if finding.row is not None:
                where += f" row {finding.row}"
            if finding.column:
                where += f" [{finding.column}]"
            print(f"{finding.severity.upper()} {finding.code} {where}: "
                  f"{finding.message}")
        status = "OK" if report.ok else "FAILED"
        print(f"seedorder: {status} - {len(report.counts)} table(s), "
              f"{total} row(s), {len(report.errors)} error(s), "
              f"{len(report.warnings)} warning(s)")
        if report.table_order:
            print("table order: " + " -> ".join(report.table_order))
        if args.order and report.order:
            print("insert order:")
            for i, entry in enumerate(report.order, start=1):
                key = f" {entry['key']}" if entry["key"] else ""
                print(f"  {i}. {entry['table']} row {entry['row']}{key}")

    if report.errors or (args.strict and report.warnings):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
