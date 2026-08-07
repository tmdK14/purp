"""Plan 7 Phase 4 — the pinned, network-free secret scanner.

The repository must be clean of high-signal secret material, and the scanner's
private-key PEM pattern must actually match a private-key header. No tracked file
is written by this test; the PEM header is asserted against the compiled pattern
in memory only.
"""
from __future__ import annotations

import sys
from pathlib import Path

# repo root = the parents of apps/api (…/apps/api/app/tests/<this file>).
_REPO_ROOT = Path(__file__).resolve().parents[4]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts.secret_scan import _PATTERNS, scan  # noqa: E402


def test_repository_is_clean_of_high_signal_secrets():
    findings = scan()
    assert findings == [], "secret scan findings (values not shown): " + "; ".join(findings)


def test_private_key_pem_pattern_matches_a_header():
    patterns = dict(_PATTERNS)
    assert "private_key_pem" in patterns
    pem_pattern = patterns["private_key_pem"]
    # A bare private-key PEM header must match (assembled at runtime; not written).
    header = "-" * 5 + "BEGIN PRIVATE KEY" + "-" * 5
    assert pem_pattern.search(header) is not None
    # And an ordinary line must not.
    assert pem_pattern.search("just a normal line of text") is None
