"""``purp-admin recovery report`` -- run the read-only integrity suite against a
database and emit the machine-readable report.

Read-only: it opens a session and runs ``run_integrity`` (only SELECTs). By
default the report is REDACTED (safe to print/log). ``--full`` produces the
protected, un-redacted report and, because that may contain sensitive detail,
REQUIRES ``--output`` so the detail lands in a file rather than the terminal.

Exit code: 0 when the report is ``ok`` (no critical/high findings), 3 when it is
not ``ok`` (useful for drills/CI), 2 on misuse.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ._local import (
    LocalCommandError,
    ensure_app_on_path,
    require_environment_for_db,
    resolve_database_url,
)


def run_recovery_report_cmd(args: argparse.Namespace) -> int:
    try:
        url = resolve_database_url(args.database_url)
        require_environment_for_db(url, args)
    except LocalCommandError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.full and not args.output:
        print(
            "error: --full produces an un-redacted report and requires --output "
            "to write it to a protected file (not the terminal)",
            file=sys.stderr,
        )
        return 2

    ensure_app_on_path()
    from ..restore_verify import run_recovery_report

    report = run_recovery_report(database_url=url, redacted=not args.full)
    text = json.dumps(report, indent=2, sort_keys=True, default=str)

    if args.output:
        Path(args.output).write_text(text + "\n", encoding="utf-8")
        print(f"recovery report written: {args.output} (ok={report.get('ok')})")
    elif args.json:
        print(text)
    else:
        print(f"recovery report: ok={report.get('ok')}")
        print(f"  counts: {report.get('counts_by_severity')}")
        print(f"  checks_run: {len(report.get('checks_run', []))}")
        for finding in report.get("findings", []):
            print(f"  [{finding.get('severity')}] {finding.get('code')} "
                  f"-> {finding.get('target')}")

    return 0 if report.get("ok") else 3
