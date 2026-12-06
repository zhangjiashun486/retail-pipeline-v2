import argparse
import json
import sqlite3
import sys
from pathlib import Path

from .dashboard import render_report
from .parquet import export_parquet
from .source import PipelineError
from .store import daily_totals, load_file, rebuild_ledger, report, verify


def print_report(result):
    source, rows, orders, amounts = (result[key] for key in ("source", "rows", "orders", "amount_gbp"))
    print(f"Source: {source['source_name']} ({source['source_bytes']:,} bytes, {source['encoding']})")
    print(f"Batch:  {result['batch']}")
    print(f"Rows:   {rows['input']:,} input / {rows['accepted']:,} accepted / {rows['quarantined']:,} quarantined")
    print(f"Sales/return lines: {orders['sale_lines']:,} / {orders['return_lines']:,}")
    print(f"Sales/return invoices: {orders['sale_invoices']:,} / {orders['return_invoices']:,}")
    print(f"Unique customers: {orders['customers']:,}")
    print(f"GBP: {amounts['gross']} gross - {amounts['returns']} returns = {amounts['net']} net")
    if result["quarantine"]:
        print("\nQuarantine:")
        for reason, count in sorted(result["quarantine"].items(), key=lambda item: (-item[1], item[0])):
            print(f"  {reason:24} {count:>9,}")
    if result["daily_country"]:
        print("\nTop 10 day/country groups by net GBP:")
        for row in sorted(result["daily_country"], key=lambda row: -int(row["net_gbp"].replace(".", "")))[:10]:
            print(f"  {row['day']}  {row['country']:28} {row['net_gbp']:>15}")


def print_daily(result):
    print(f"Merged day/country totals: {len(result['groups'])} groups")
    for row in result["groups"]:
        print(f"  {row['day']}  {row['country']:28} {row['net_gbp']:>14}")


def main():
    parser = argparse.ArgumentParser(description="Transactional Online Retail CSV pipeline")
    parser.add_argument("--db", type=Path, default=Path("output/retail.sqlite3"), help="SQLite database")
    commands = parser.add_subparsers(dest="command", required=True)
    load_parser = commands.add_parser("load", help="load a single CSV as an immutable batch")
    load_parser.add_argument("source", type=Path)
    report_parser = commands.add_parser("report", help="report one committed batch")
    report_parser.add_argument("batch")
    formats = report_parser.add_mutually_exclusive_group()
    formats.add_argument("--json", action="store_true", help="include all daily/country groups as JSON")
    formats.add_argument("--html", action="store_true", help="render an offline aggregate dashboard")
    commands.add_parser("verify", help="reconcile every batch against persisted details")
    daily_parser = commands.add_parser("daily", help="merged day/country totals across every batch")
    daily_parser.add_argument("--json", action="store_true", help="emit every merged group as JSON")
    commands.add_parser("rebuild", help="backfill the merged ledger from batches loaded earlier")
    export_parser = commands.add_parser("export-parquet", help="export a committed batch to typed Parquet")
    export_parser.add_argument("batch")
    export_parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    db_path = args.db.resolve()
    try:
        if args.command == "load":
            result = load_file(db_path, args.source.resolve())
        elif args.command == "report":
            result = report(db_path, args.batch)
            if args.html:
                print(render_report(result))
                return 0
            if not args.json:
                print_report(result)
                return 0
        elif args.command == "verify":
            result = verify(db_path)
        elif args.command == "daily":
            result = daily_totals(db_path)
            if not args.json:
                print_daily(result)
                return 0
        elif args.command == "rebuild":
            result = rebuild_ledger(db_path)
        else:
            result = export_parquet(db_path, args.batch, args.destination.resolve())
    except (PipelineError, OSError, UnicodeError, sqlite3.Error) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
