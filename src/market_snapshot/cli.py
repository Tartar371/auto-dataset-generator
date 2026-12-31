"""Command-line access and data-quality checks."""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path
from typing import Any

from .client import Client, SnapshotError, load_snapshot


def _csv_value(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True)
    # Prevent formulas when untrusted strings are opened in a spreadsheet.
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def _write_csv(rows, output):
    fields = list(dict.fromkeys(k for row in rows for k in row))
    if not fields:
        return
    writer = csv.DictWriter(output, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: _csv_value(v) for k, v in row.items()})


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Read and validate daily market/tech snapshots")
    where = parser.add_mutually_exclusive_group()
    where.add_argument("--day", help="historical YYYY-MM-DD")
    where.add_argument("--file", type=Path, help="local JSON file (no network)")
    parser.add_argument("--require-complete", action="store_true", help="fail if any collector failed")
    parser.add_argument("--max-age-hours", type=float, help="fail on a stale or future timestamp")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("summary", help="date, generation time and collector status")
    sub.add_parser("validate", help="validate and report the source coverage")
    p = sub.add_parser("source", help="one collector as JSON")
    p.add_argument("name")
    p = sub.add_parser("csv", help="items from one collector as spreadsheet-safe CSV")
    p.add_argument("name")
    args = parser.parse_args(argv)
    try:
        if args.file:
            snap = load_snapshot(args.file)
        elif args.day:
            snap = Client().day(args.day)
        else:
            snap = Client().latest()
        if args.require_complete:
            snap.require_complete()
        if args.max_age_hours is not None:
            age = args.max_age_hours
            if not 0 <= age < float("inf"):
                raise SnapshotError("max age must be finite and nonnegative")
            seconds = snap.age_seconds()
            if seconds < 0 or seconds > age * 3600:
                raise SnapshotError(f"snapshot time outside maximum age: {seconds/3600:.1f} hours")
        if args.command in ("summary", "validate"):
            result = {
                "date": snap.day, "generated_at": snap.generated_at.isoformat(),
                "status": snap.status, "ok_collectors": list(snap.ok_collectors),
                "failed_collectors": list(snap.failed_collectors),
            }
            print(json.dumps(result, indent=2, ensure_ascii=False))
        elif args.command == "source":
            print(json.dumps(snap.source(args.name), indent=2, ensure_ascii=False))
        else:
            _write_csv(snap.records(args.name), sys.stdout)
        return 0
    except (SnapshotError, OSError) as exc:
        print(f"market-snapshot: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
