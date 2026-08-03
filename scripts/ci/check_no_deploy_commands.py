#!/usr/bin/env python3
"""Fail if a "no-deploy" CI workflow contains a prohibited cloud-mutating command.

Background
----------
An earlier verification workflow implemented this check inline with
``grep -REn "…|railway +up" .github/workflows/plan6a-verify.yml``. That grep
matched **its own pattern line** inside the workflow file, so the guard failed on
itself regardless of the real content (a self-match false positive).

This module fixes that class of bug by:

* scanning **only the files passed as arguments** (the specific no-deploy
  workflows you want to keep deploy-free) — it never scans itself, and it never
  scans an intended-deploy workflow you did not list;
* inspecting **only the executable ``run:`` script content** of workflow steps,
  not step ``name:`` text, comments, or arbitrary documentation — so a policy
  note like ``- name: "never run railway up"`` does not trip the guard;
* matching **command invocations** (token-boundary regexes), not the literal
  text of the detection patterns themselves.

It intentionally does NOT weaken detection: a real ``run: railway up`` (or
``terraform apply``/``import``/``destroy``, ``gcloud … create/delete``,
``wrangler pages deploy``) in a scanned file fails the check with exit code 1.

Usage
-----
    python scripts/ci/check_no_deploy_commands.py .github/workflows/plan6a-verify.yml [more.yml ...]

Exit code 0 = clean, 1 = at least one violation (details printed to stderr),
2 = usage error / unreadable file.
"""
from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path

# Prohibited cloud-MUTATING command invocations. Each matches the command +
# a mutating verb at a token boundary. These are deploy/provision/destroy
# operations that a *verification* workflow must never perform.
FORBIDDEN_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("railway deploy (railway up)", re.compile(r"(?<![\w./-])railway\s+up(?![\w-])")),
    ("terraform mutate", re.compile(r"(?<![\w./-])terraform\s+(?:apply|import|destroy)(?![\w-])")),
    ("gcloud create/delete", re.compile(r"(?<![\w./-])gcloud\s+[\w .=/-]*?\b(?:create|delete)(?![\w-])")),
    ("wrangler pages deploy", re.compile(r"(?<![\w./-])wrangler\s+pages\s+deploy(?![\w-])")),
]


@dataclass(frozen=True)
class Violation:
    file: str
    line: int
    label: str
    snippet: str


def _strip_shell_comment(line: str) -> str:
    """Remove a trailing/whole-line shell comment, respecting simple quotes.

    Good enough for CI ``run:`` scripts: a ``#`` that is not inside a single/
    double quoted span starts a comment.
    """
    out: list[str] = []
    quote: str | None = None
    i = 0
    while i < len(line):
        ch = line[i]
        if quote:
            out.append(ch)
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
            out.append(ch)
        elif ch == "#":
            break  # start of comment
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def iter_run_command_lines(text: str) -> list[tuple[int, str]]:
    """Yield (1-based line number, command text) for every executable line that
    is part of a step ``run:`` script (inline or ``|``/``>`` block scalar).

    Only ``run:`` content is returned — ``name:``, ``uses:``, keys, YAML comment
    lines, and shell comments are excluded.
    """
    results: list[tuple[int, str]] = []
    lines = text.splitlines()
    n = len(lines)
    i = 0
    run_key_re = re.compile(r"^(?P<indent>\s*)(?:-\s+)?run:\s*(?P<rest>.*)$")
    while i < n:
        raw = lines[i]
        m = run_key_re.match(raw)
        if not m:
            i += 1
            continue
        indent = len(m.group("indent"))
        rest = m.group("rest").strip()
        if rest and rest[0] in "|>":
            # Block scalar: consume more-indented following lines.
            i += 1
            block_indent: int | None = None
            while i < n:
                bl = lines[i]
                if bl.strip() == "":
                    i += 1
                    continue
                cur_indent = len(bl) - len(bl.lstrip())
                if cur_indent <= indent:
                    break  # dedented out of the block
                if block_indent is None:
                    block_indent = cur_indent
                cmd = _strip_shell_comment(bl.strip())
                if cmd.strip():
                    results.append((i + 1, cmd))
                i += 1
            continue
        elif rest:
            # Inline: `run: <command>`  (may be quoted)
            unq = rest
            if len(unq) >= 2 and unq[0] == unq[-1] and unq[0] in ("'", '"'):
                unq = unq[1:-1]
            cmd = _strip_shell_comment(unq)
            if cmd.strip():
                results.append((i + 1, cmd))
        i += 1
    return results


def scan_text(text: str, filename: str = "<text>") -> list[Violation]:
    violations: list[Violation] = []
    for lineno, cmd in iter_run_command_lines(text):
        for label, pat in FORBIDDEN_PATTERNS:
            if pat.search(cmd):
                violations.append(Violation(filename, lineno, label, cmd.strip()[:120]))
    return violations


def scan_files(paths: list[str]) -> list[Violation]:
    all_violations: list[Violation] = []
    for p in paths:
        text = Path(p).read_text(encoding="utf-8")
        all_violations.extend(scan_text(text, p))
    return all_violations


def main(argv: list[str]) -> int:
    files = argv[1:]
    if not files:
        print("usage: check_no_deploy_commands.py <workflow.yml> [<workflow.yml> ...]", file=sys.stderr)
        return 2
    try:
        violations = scan_files(files)
    except OSError as exc:
        print(f"error reading file: {exc}", file=sys.stderr)
        return 2
    if violations:
        print("Prohibited cloud-mutating command(s) found in no-deploy workflow(s):", file=sys.stderr)
        for v in violations:
            print(f"  {v.file}:{v.line}: [{v.label}] {v.snippet}", file=sys.stderr)
        return 1
    print(f"no-deploy guard: {len(files)} file(s) clean (no apply/import/create/delete/deploy/up)")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main(sys.argv))
