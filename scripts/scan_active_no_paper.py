#!/usr/bin/env python
"""Active-code no-paper / no-simulation scan (Plan 6A gate).

Fails (exit 1) if paper-trading / simulated-live **feature** references appear
in the active product runtime outside the approved allowlist. This is the
backend counterpart to ``scripts/scan-no-paper.mjs`` (the frontend release
gate): together they enforce that no active module reintroduces a
paper/simulation execution, balance, or performance surface.

Design notes
------------
* The gate matches paper/simulation *features* (paper trading modes, paper
  balances/grants/NAV, simulated fills, synthetic pnl, ``PAPER_USDC``, forward
  paper, shadow execution), not the bare substring ``paper`` -- so lucide's
  ``Paperclip`` icon, CSS ``box-shadow`` and the like never trip it.
* It is **negation aware**: a line that reads as a fail-closed guard or a
  removal marker (``never simulate``, ``refusing to simulate``, ``removed``,
  ``archived``, ``do not reintroduce`` ...) is not a violation. This mirrors the
  ``scan-no-paper.mjs`` comment that removal-marker prose must not trip the gate.
* Scope (``ENFORCED_ROOTS``) is the surface that is free of paper features after
  Plan 6A's deletion pass: the background jobs, the live-venue adapters, and the
  live frontend apps. Two active surfaces are intentionally out of the enforced
  scope and tracked by ``docs/live-trading/plan6a-paper-removal-inventory.md``:
    - ``app/trading/**`` fail-closed guards and the audited *immutable* paper
      archive (``app/trading/models/immutability.py`` names the archived paper
      SQLModel tables solely to freeze them). These are proven by
      ``app/tests/trading/test_no_simulation_runtime.py`` /
      ``test_phase11_live_guards.py``.
    - the generated ``packages`` client and ``openapi/**`` snapshot, whose paper
      references are regenerated away by the contract export; they are gated by
      the frontend ``scripts/scan-no-paper.mjs`` release gate instead. The
      ``app/v1`` runtime is now IN scope: the V1 vault/deployment/order/credential
      contract accepts only ``restricted_live``.

Usage: ``python scripts/scan_active_no_paper.py`` (exit 0 = clean).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# --- enforced scope -------------------------------------------------------
# (root relative to REPO_ROOT, allowed file suffixes). Directories only.
ENFORCED_ROOTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("apps/api/app/jobs", (".py",)),
    ("apps/api/app/venues", (".py",)),
    # Plan 6A (agent paper-vault removal): the public HTTP surface no longer
    # exposes any paper-vault create/tick/list operation, so the API routers are
    # now enforced free of paper-vault features.
    ("apps/api/app/api", (".py",)),
    # Plan 6A (V1 vault live-mode): the V1 runtime no longer accepts the
    # simulated ``paper``/``shadow`` vault, deployment, order or credential
    # vocabulary -- ``restricted_live`` is the only accepted mode. The whole
    # ``app/v1`` tree is now enforced free of active paper/simulation features
    # (legacy at-rest rows are archived by the ``v1_vault_live_mode`` migration
    # and named only in the allowlisted alembic history + rejection tests).
    ("apps/api/app/v1", (".py",)),
    # Integration-readiness increment: the no-paper gate is now GLOBAL across the
    # active backend runtime. The whole app-service layer, the trading runtime,
    # the standalone signer/emergency services and the active scripts must be free
    # of active paper/shadow/simulation features. Legacy at-rest definitions and
    # fail-closed rejection guards are allowlisted below (see is_allowlisted):
    # immutable alembic history, the archived-model immutability guard, the
    # config rejection guard, and the rejection/migration tests.
    ("apps/api/app/services", (".py",)),
    ("apps/api/app/schemas", (".py",)),
    ("apps/api/app/trading", (".py",)),
    ("services/signer", (".py",)),
    ("services/purp-lighter-signer", (".py",)),
    ("services/emergency-controller", (".py",)),
    ("services/emergency-gateway", (".py",)),
    ("scripts", (".py", ".mjs")),
    ("apps/app/app", (".ts", ".tsx", ".js", ".jsx")),
    ("apps/app/components", (".ts", ".tsx", ".js", ".jsx")),
    ("apps/app/lib", (".ts", ".tsx", ".js", ".jsx")),
    ("apps/app/features", (".ts", ".tsx", ".js", ".jsx")),
    ("apps/web/app", (".ts", ".tsx", ".js", ".jsx")),
    ("apps/web/components", (".ts", ".tsx", ".js", ".jsx")),
    ("apps/web/lib", (".ts", ".tsx", ".js", ".jsx")),
    ("apps/web/features", (".ts", ".tsx", ".js", ".jsx")),
)

# Directories never scanned (vendor / build / generated).
SKIP_DIR_PARTS = frozenset({
    "node_modules", ".next", "out", "dist", "build", ".wrangler", "coverage",
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".git",
    ".venv", "venv", "e2e", "__tests__",
})

# --- allowlist (paths permitted to contain paper tokens) ------------------
# Kept intentionally small: alembic history (immutable), documentation, the
# rejection-proving tests, and the scan scripts themselves.
_ALLOW_BASENAME_PREFIXES = (
    "test_no_simulation",
    "test_phase11",
    "test_config_deprecations",
    "scan_active_no_paper",
)


def is_allowlisted(path: Path) -> bool:
    posix = path.as_posix()
    if "/alembic/versions/" in posix:
        return True
    if "/docs/" in posix or path.suffix == ".md":
        return True
    name = path.name
    if name == "scan-no-paper.mjs" or name == "scan_active_no_paper.py":
        return True
    # Migration-safe legacy definition: the archived-model immutability guard
    # names the frozen paper tables solely to BLOCK writes to them. It is not
    # active paper runtime; it is the enforcement that keeps them read-only.
    if posix.endswith("app/trading/models/immutability.py"):
        return True
    # PG16 migration matrices seed paper/shadow rows only to PROVE the migration
    # rejects/archives them (migration-safety proofs, not active paper runtime).
    if name.endswith("_pg_matrix.py"):
        return True
    # ``test_*paper*`` rejection tests + the other named rejection suites.
    stem = name
    if stem.startswith("test_") and "paper" in stem:
        return True
    if any(stem.startswith(prefix) for prefix in _ALLOW_BASENAME_PREFIXES):
        return True
    # Structural test/spec exemptions (mirrors scan-no-paper.mjs).
    if ".test." in name or ".spec." in name:
        return True
    return False


# --- forbidden paper / simulated-live feature patterns --------------------
FORBIDDEN: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"paper[\s_\-]*trading",
        r"paper[\s_\-]*balance",
        r"paper[\s_\-]*grant",
        r"paper[\s_\-]*nav",
        r"paper[\s_\-]*agent",
        r"paper[\s_\-]*vault",
        r"paper[\s_\-]*performance",
        r"paper[\s_\-]*fill",
        r"paper[\s_\-]*position",
        r"paper[\s_\-]*pnl",
        r"forward[\s_\-]*paper",
        r"PAPER_USDC",
        r"simulated[\s_\-]*(?:fill|order|pnl|position|balance|live|execution|nav|trade)",
        r"synthetic[\s_\-]*(?:fill|position|pnl|equity|nav|balance)",
        r"fake[\s_\-]*fill",
        r"mock[\s_\-]*execution",
        r"fallback[\s_\-]*execution",
        r"shadow[\s_\-]*(?:execution|mode|trading|fill)",
        r"""mode\s*[:=]=?\s*["']paper["']""",
        r"""mode\s*[:=]=?\s*["']shadow["']""",
        r"""environment\s*[:=]=?\s*["']paper["']""",
    )
)

# Removal-marker / fail-closed-guard context. A matching line that also reads as
# a negation or an archival/removal note is not a reintroduction and is ignored.
_NEGATION = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"refus",
        r"never",
        r"n't",
        r"cannot",
        r"no\s+(?:paper|simulat|mock|synthetic|fallback|live|default)",
        r"not\s+(?:paper|simulat)",
        r"without",
        r"no\s+real",
        r"must\s+never",
        r"is\s+not",
        r"are\s+not",
        r"none\s+of",
        r"disabled",
        r"removed",
        r"forbidden",
        r"reject",
        r"archiv",
        r"frozen",
        r"read[\s\-]?only",
        r"immutab",
        r"preserved\s+for",
        r"retained\s+for",
        r"safe[\s\-]?stop",
        r"deprecat",
        r"unavailable",
        r"fabricat",
        r"trust\s+guard",
        r"legacy",
        r"do\s+not\s+reintroduce",
        r"have\s+no\s+place",
        r"not\s+a\s+live",
    )
)


def _is_guarded(line: str) -> bool:
    return any(rx.search(line) for rx in _NEGATION)


# A removal-marker/negation can span a multi-line docstring: the guard word
# ("never", "removed", "no longer" ...) often sits on the sentence's first
# physical line while a forbidden token lands on the next wrapped line. Treat a
# matching line as guarded when the negation appears within this many lines
# above it, so removal-marker prose is not a violation regardless of wrapping.
_NEGATION_LOOKBACK = 3


def find_violations(text: str, path: Path) -> list[tuple[int, str]]:
    """Return (line_number, line) pairs that reintroduce a paper feature."""
    lines = text.splitlines()
    hits: list[tuple[int, str]] = []
    for index, line in enumerate(lines):
        if _is_guarded(line):
            continue
        if not any(rx.search(line) for rx in FORBIDDEN):
            continue
        window = lines[max(0, index - _NEGATION_LOOKBACK):index]
        if any(_is_guarded(prior) for prior in window):
            continue
        hits.append((index + 1, line.strip()[:120]))
    return hits


def iter_source_files(repo_root: Path = REPO_ROOT):
    for rel, suffixes in ENFORCED_ROOTS:
        root = repo_root / rel
        if not root.exists():
            continue
        # A root may be a single file (precise Launchpad-surface scoping) or a
        # directory (walked recursively).
        candidates = [root] if root.is_file() else sorted(root.rglob("*"))
        for path in candidates:
            if not path.is_file() or path.suffix not in suffixes:
                continue
            if any(part in SKIP_DIR_PARTS for part in path.parts):
                continue
            if is_allowlisted(path):
                continue
            yield path


def scan_report(repo_root: Path = REPO_ROOT) -> tuple[list[str], int]:
    """Return ``(violations, files_scanned)``.

    ``files_scanned`` counts every in-scope, non-allowlisted file inspected. A
    run that inspected ZERO files is not evidence the tree is clean -- it almost
    always means the scanner was pointed at the wrong root -- so callers (and
    :func:`main`) must fail closed on ``files_scanned == 0``.
    """
    violations: list[str] = []
    files_scanned = 0
    for path in iter_source_files(repo_root):
        files_scanned += 1
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for lineno, snippet in find_violations(text, path):
            rel = path.relative_to(repo_root).as_posix()
            violations.append(f"{rel}:{lineno}: {snippet}")
    return violations, files_scanned


def scan(repo_root: Path = REPO_ROOT) -> list[str]:
    violations, _ = scan_report(repo_root)
    return violations


def _count_forbidden_matches(text: str) -> int:
    total = 0
    for line in text.splitlines():
        if any(rx.search(line) for rx in FORBIDDEN):
            total += 1
    return total


def _reference_counts(repo_root: Path = REPO_ROOT) -> tuple[int, int]:
    """Count paper references in the two *allowed* buckets, for §10 reporting.

    - historical: immutable Alembic revision history + documentation/markdown;
    - rejection-test: the ``test_*paper*`` / named rejection suites that exist
      precisely to PROVE paper is rejected / its routes 404.
    """
    historical = 0
    rejection = 0
    for path in sorted(repo_root.rglob("*")):
        if not path.is_file() or path.suffix not in {".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".md"}:
            continue
        if any(part in SKIP_DIR_PARTS for part in path.parts):
            continue
        posix = path.as_posix()
        is_history = "/alembic/versions/" in posix or "/docs/" in posix or path.suffix == ".md"
        name = path.name
        is_rejection = name.startswith("test_") and "paper" in name
        if not (is_history or is_rejection):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        count = _count_forbidden_matches(text)
        if is_history:
            historical += count
        elif is_rejection:
            rejection += count
    return historical, rejection


def main() -> int:
    violations, files_scanned = scan_report()
    historical, rejection = _reference_counts()
    if files_scanned == 0:
        # A scan that inspected nothing must never pass CI: it is almost always
        # a wrong-root invocation, not proof the runtime is paper-free.
        sys.stderr.write("FAIL: no files scanned (wrong root?)\n")
        sys.stderr.write("files scanned: 0\n")
        return 1
    if violations:
        sys.stderr.write(
            "FAIL: active-code paper/simulation scan found "
            f"{len(violations)} prohibited reference(s):\n"
        )
        sys.stderr.write("\n".join(violations) + "\n")
        sys.stderr.write(f"active violations: {len(violations)}\n")
        sys.stderr.write(f"historical allowed references: {historical}\n")
        sys.stderr.write(f"rejection-test references: {rejection}\n")
        sys.stderr.write(f"files scanned: {files_scanned}\n")
        return 1
    sys.stdout.write(
        "OK: no prohibited paper/simulation references in the active "
        "backend + frontend runtime\n"
    )
    sys.stdout.write("active violations: 0\n")
    sys.stdout.write(f"historical allowed references: {historical}\n")
    sys.stdout.write(f"rejection-test references: {rejection}\n")
    sys.stdout.write(f"files scanned: {files_scanned}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
