"""Release gate: the signing-domain verification harness skips safely (Plan 3)."""
from __future__ import annotations

import os
import pathlib
import subprocess
import sys

_HARNESS = pathlib.Path(__file__).resolve().parents[5] / "scripts" / "verify_signing_domain.py"


def test_verification_harness_skips_safely_without_config():
    env = {k: v for k, v in os.environ.items() if not k.startswith("PURP_SIGNING")}
    result = subprocess.run(
        [sys.executable, str(_HARNESS)], capture_output=True, text=True, env=env,
    )
    assert result.returncode == 0, result.stderr
    assert "SKIPPED" in result.stdout
    assert "PRIVATE" not in result.stdout.upper()
