"""Build provenance + runtime artifact self-verification (``/health/build``).

The readiness gate needs to answer one question with no trust in the deployer's
word: *is the code running in this container exactly the code that was attested
at build time?* ``scripts/make_build_attestation.py`` records the deployed
tree's hash into ``build_info.json``; this module recomputes the same hash over
the *running* ``app/`` tree and reports whether they match.

Two independent failure modes are both surfaced as "no match":

* the committed ``build_info.json`` placeholder carries ``null`` values (a build
  that never ran the attestation step) — ``tree_match`` is ``False`` because
  ``null != <hex>``;
* a running tree that differs from the attested one (drift, hand-edit, wrong
  artifact) — the recomputed hash simply differs.

Only sanitized, non-secret provenance fields are ever passed through. This
module reads source files and one JSON manifest; it never touches the database,
the network, or any secret.
"""
from __future__ import annotations

import functools
import json
import os
from pathlib import Path

from app.ops.artifact_hash import tree_sha256

__all__ = ["load_build_info", "runtime_tree", "APPS_API_ROOT"]

# ``.../apps/api/app/ops/build_health.py`` -> parents[2] == ``.../apps/api``.
# In the container image (``/app/app/ops/build_health.py``) this resolves to
# ``/app``, the service root ``artifact_hash`` hashes the ``app/`` tree under.
APPS_API_ROOT = Path(__file__).resolve().parents[2]

# The *only* fields copied out of ``build_info.json``. An allow-list (never a
# passthrough of the whole file) keeps a future field — or the ``_note`` — from
# silently reaching an unauthenticated surface.
_PASSTHROUGH_KEYS = (
    "schema",
    "service_root",
    "source_git_sha",
    "build_timestamp_utc",
    "tree_sha256",
    "migration_head",
    "no_paper_active_violations",
    "no_paper_files_scanned",
    "scanner_sha256",
)


def _build_info_path() -> Path:
    """Path to ``build_info.json``: ``PURP_BUILD_INFO_PATH`` else the API root."""
    override = os.environ.get("PURP_BUILD_INFO_PATH")
    if override:
        return Path(override)
    return APPS_API_ROOT / "build_info.json"


def load_build_info() -> dict | None:
    """Return the sanitized build-info fields, or ``None`` if absent/corrupt.

    Fail closed: a missing file, unreadable path, or non-JSON / non-object
    content yields ``None`` so callers treat it as "no provenance available"
    rather than raising or leaking a parse error.
    """
    try:
        raw = _build_info_path().read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return {key: data.get(key) for key in _PASSTHROUGH_KEYS}


@functools.lru_cache(maxsize=1)
def _runtime_tree_cached() -> tuple[str, int]:
    return tree_sha256(APPS_API_ROOT)


def runtime_tree(*, use_cache: bool = True) -> tuple[str, int]:
    """``(tree_sha256_hex, file_count)`` for the running ``app/`` tree.

    Cached (``lru_cache``) because the tree cannot change within a process's
    lifetime, so recomputing a whole-source hash on every health probe would be
    wasteful. Tests pass ``use_cache=False`` (or call
    ``_runtime_tree_cached.cache_clear()``) to observe a freshly written tree.
    """
    if use_cache:
        return _runtime_tree_cached()
    return tree_sha256(APPS_API_ROOT)
