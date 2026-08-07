"""Deterministic, network-free secret scanner (Plan 7, Phase 4).

Scans git-tracked text files for HIGH-SIGNAL secret material only (no entropy
heuristics, so it is deterministic and false-positive-resistant): private-key
PEM blocks, cloud access-key ids, and long literals assigned to obviously-secret
variable names. Test fixtures and documentation that deliberately contain
example/placeholder tokens are allowlisted by path.

Exit 0 = clean; exit 1 = findings (prints file:line:pattern, never the secret
value). Intended as a fast, pinned CI gate that never reaches the network.
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# Paths whose contents are allowed to contain example/placeholder tokens.
_ALLOWLIST_SUBSTRINGS = (
    "/tests/",
    "/test/",
    "test_",
    ".test.",
    "/docs/",
    "/research/",
    ".md",
    "openapi/openapi.json",
    "scripts/secret_scan.py",  # this file's own patterns
    ".lock",
    "package-lock.json",
)

# High-signal patterns. Each: (name, compiled regex). Values are never printed.
_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key_pem", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----")),
    ("aws_access_key_id", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("aws_secret_access_key", re.compile(r"(?i)aws_secret_access_key\s*[:=]\s*['\"][0-9a-zA-Z/+]{40}['\"]")),
    ("generic_private_key_hex", re.compile(r"(?i)\b(?:private_key|privkey|secret_key|signing_key)\b\s*[:=]\s*['\"]0x?[0-9a-fA-F]{64}['\"]")),
    ("bearer_secret_assignment", re.compile(r"(?i)\b(?:api_secret|client_secret|app_secret|kms_key|signer_token)\b\s*[:=]\s*['\"][A-Za-z0-9_\-]{24,}['\"]")),
    ("slack_token", re.compile(r"\bxox[baprs]-[0-9A-Za-z\-]{10,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z\-_]{35}\b")),
)


def _tracked_files() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files"], cwd=REPO_ROOT, capture_output=True, text=True, check=True
    )
    return [line for line in out.stdout.splitlines() if line.strip()]


def _is_allowlisted(path: str) -> bool:
    lower = path.lower()
    return any(sub in lower for sub in _ALLOWLIST_SUBSTRINGS)


def scan() -> list[str]:
    findings: list[str] = []
    for rel in _tracked_files():
        if _is_allowlisted(rel):
            continue
        fpath = REPO_ROOT / rel
        try:
            if fpath.stat().st_size > 2_000_000:  # skip very large blobs
                continue
            text = fpath.read_text(encoding="utf-8", errors="ignore")
        except (OSError, ValueError):
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            for name, pat in _PATTERNS:
                if pat.search(line):
                    findings.append(f"{rel}:{lineno}: {name}")
    return findings


def main() -> int:
    findings = scan()
    if findings:
        print("SECRET SCAN: findings (values not shown):", file=sys.stderr)
        for f in findings:
            print(f"  {f}", file=sys.stderr)
        print(f"SECRET SCAN: {len(findings)} finding(s)", file=sys.stderr)
        return 1
    print("SECRET SCAN: clean (no high-signal secret material in tracked files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
