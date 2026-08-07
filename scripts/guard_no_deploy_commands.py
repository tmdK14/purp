#!/usr/bin/env python
"""Structured no-deploy guard for the verification workflows.

The old guard was an inline ``grep`` over the whole workflow file, so it matched
its own regex definition, comments and step names -- a self-referential false
positive. This guard is YAML-aware: it parses each workflow with ``yaml.safe_load``
(which discards comments) and inspects ONLY the executable shell in
``jobs.*.steps[].run`` strings. A prohibited *deploy* command (an actual
mutating deploy, not a lint/validate/plan) fails the guard; mentions of those
tokens in comments, step ``name``s, ``if:`` guards or inside ``echo`` strings do
not.

Usage::

    python scripts/guard_no_deploy_commands.py [workflow.yml ...]

With no arguments it checks the no-deploy verification workflows
(``plan6a-verify`` + the two PG16 matrices). ``contracts.yml`` is intentionally
NOT a default target: it carries an authored-but-gated ``railway up`` deploy job.

Exit 0 when no prohibited deploy command is present; exit 1 (with a report)
otherwise.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Iterable

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]

DEFAULT_WORKFLOWS = (
    ".github/workflows/plan6a-verify.yml",
    ".github/workflows/v1-vault-mode-pg16-matrix.yml",
    ".github/workflows/agent-deployment-mode-pg16-matrix.yml",
)

# Prohibited *mutating deploy* commands, anchored at the START of a shell command
# segment. ``terraform validate|fmt|plan`` and ``wrangler`` non-deploy verbs are
# intentionally allowed; only the mutating verbs are prohibited.
PROHIBITED: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"railway\s+up\b",
        r"railway\s+(?:deploy|redeploy)\b",
        r"terraform\s+(?:apply|import|destroy)\b",
        r"gcloud\b.*\b(?:create|delete)\b",
        r"wrangler\s+pages\s+deploy\b",
        r"wrangler\s+deploy\b",
    )
)

def _split_segments(line: str) -> list[str]:
    """Split a shell line into command segments on ``&&``/``||``/``;``/``|``/``&``,
    but NOT inside single or double quotes (so a quoted regex alternation such as
    grep's ``"a|b"`` is one segment, and its head command is ``grep`` -- not a
    deploy command)."""
    segments: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        two = line[i:i + 2]
        if two in ("&&", "||"):
            segments.append("".join(buf))
            buf = []
            i += 2
            continue
        if ch in (";", "|", "&"):
            segments.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    segments.append("".join(buf))
    return segments
# Leading ``sudo`` and ``NAME=value`` env-assignment prefixes to strip before
# matching, so ``RAILWAY_TOKEN=x railway up`` still matches at the command head.
_ENV_PREFIX = re.compile(r"^(?:sudo\s+|[A-Za-z_][A-Za-z0-9_]*=(?:\"[^\"]*\"|'[^']*'|\S+)\s+)+")


def _command_head(segment: str) -> str:
    """Return the segment with leading sudo/env-assignment prefixes stripped."""
    return _ENV_PREFIX.sub("", segment.strip())


def _segment_is_prohibited(segment: str) -> bool:
    head = _command_head(segment)
    return any(rx.match(head) for rx in PROHIBITED)


def _iter_run_blocks(workflow: dict) -> Iterable[tuple[str, int, str]]:
    """Yield (job_name, step_index, run_string) for every step that has ``run:``."""
    jobs = workflow.get("jobs") if isinstance(workflow, dict) else None
    if not isinstance(jobs, dict):
        return
    for job_name, job in jobs.items():
        if not isinstance(job, dict):
            continue
        steps = job.get("steps")
        if not isinstance(steps, list):
            continue
        for index, step in enumerate(steps):
            if isinstance(step, dict) and isinstance(step.get("run"), str):
                yield str(job_name), index, step["run"]


def scan_workflow(path: Path) -> list[tuple[str, str, int, str]]:
    """Return (workflow, job, step_index, offending_segment) findings for one file."""
    findings: list[tuple[str, str, int, str]] = []
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    rel = path.as_posix()
    for job_name, step_index, run in _iter_run_blocks(document):
        for raw_line in run.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):  # shell comment
                continue
            for segment in _split_segments(line):
                segment = segment.strip()
                if segment and _segment_is_prohibited(segment):
                    findings.append((rel, job_name, step_index, segment))
    return findings


def scan(paths: Iterable[Path]) -> list[tuple[str, str, int, str]]:
    findings: list[tuple[str, str, int, str]] = []
    for path in paths:
        if path.exists():
            findings.extend(scan_workflow(path))
    return findings


def _resolve(argv: list[str]) -> list[Path]:
    if argv:
        return [Path(a) if Path(a).is_absolute() else REPO_ROOT / a for a in argv]
    return [REPO_ROOT / rel for rel in DEFAULT_WORKFLOWS]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workflows", nargs="*", help="workflow YAML files to check")
    args = parser.parse_args(argv)
    paths = _resolve(args.workflows)
    findings = scan(paths)
    if findings:
        for workflow, job, index, segment in findings:
            print(f"PROHIBITED: {workflow} job={job} step={index}: {segment}")
        print(f"no-deploy guard: {len(findings)} prohibited deploy command(s) found")
        return 1
    checked = sum(1 for _ in _iter_run_blocks_all(paths))
    print(f"OK: no prohibited deploy commands in {checked} workflow run-step(s)")
    return 0


def _iter_run_blocks_all(paths: Iterable[Path]) -> Iterable[tuple[str, int, str]]:
    for path in paths:
        if path.exists():
            document = yaml.safe_load(path.read_text(encoding="utf-8"))
            yield from _iter_run_blocks(document)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
