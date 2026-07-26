"""``purp-admin restore verify`` -- restore a backup into an ISOLATED database
and run the full verification chain, producing a restore report.

Never restores over the live database: the underlying ``run_restore_verify``
refuses a target equal to the configured/live URL and, for a non-obviously
isolated Postgres target, requires ``--force-empty``. No production cutover is
part of local WS4. All URLs in the report are credential-redacted.
"""
from __future__ import annotations

import argparse
import json
import sys

from ._local import (
    LocalCommandError,
    ensure_app_on_path,
    require_environment_for_db,
    require_reason,
)


def run_restore_verify_cmd(args: argparse.Namespace) -> int:
    try:
        reason = require_reason(args)
        # The environment gate applies to the *restore target* here.
        require_environment_for_db(args.target_url, args)
    except LocalCommandError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    ensure_app_on_path()
    from ..restore_verify import run_restore_verify

    runner = getattr(args, "_runner", None)
    kwargs: dict = {}
    if runner is not None:
        kwargs["runner"] = runner

    report = run_restore_verify(
        backup_dump=args.dump,
        backup_meta=args.meta or (args.dump + ".meta.json"),
        target_url=args.target_url,
        skip_restore_exec=bool(args.skip_restore_exec),
        force_empty=bool(args.force_empty),
        **kwargs,
    )
    report.setdefault("reason", reason)

    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True, default=str))
    else:
        print(f"restore verify: ok={report.get('ok')}")
        if "stage" in report:
            print(f"  stopped at stage: {report['stage']}")
        for problem in report.get("problems", []) or []:
            print(f"  problem: {problem}")
        if "alembic" in report:
            print(f"  alembic: {report['alembic']}")
        integ = report.get("integrity") or {}
        if integ:
            print(f"  integrity.ok: {integ.get('ok')}  "
                  f"counts: {integ.get('counts_by_severity')}")
        if "timings" in report:
            print(f"  timings: {report['timings']}")

    return 0 if report.get("ok") else 1
