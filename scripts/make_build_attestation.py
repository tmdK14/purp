#!/usr/bin/env python
"""Generate (and verify) the ``build_info.json`` attestation (purp-build-info/v1).

At deploy time this runs against the CLEAN export archive -- immediately before
``railway up`` -- and records, per deployed service, the provenance facts the
API ``/health/build`` surface, the signer ``/readiness`` surface, and the
``check_live_testnet_readiness`` gate later verify:

    schema, service_root, source_git_sha, build_timestamp_utc, tree_sha256,
    migration_head, no_paper_active_violations, no_paper_files_scanned,
    scanner_sha256

The tree hash uses the ONE canonical algorithm in ``app.ops.artifact_hash`` --
never reimplemented here. Two modes:

    generate:  python scripts/make_build_attestation.py --source-sha <40hex> \
                   --export-dir <dir>
    verify:    python scripts/make_build_attestation.py --check --export-dir <dir>

``--check`` recomputes ``tree_sha256`` for each service root and fails (nonzero)
if it disagrees with the recorded ``build_info.json`` -- the CI/test guard that
proves an archive was not tampered with after attestation.

This script reads only source files. It never touches the network, the
database, or any secret. Every printed line is provenance metadata (shas +
counts) -- never a credential.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

REPO_ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "purp-build-info/v1"

# Service roots that receive a ``build_info.json`` (relative to the export dir).
# ``migration_head`` is meaningful only for the API service.
_API_SERVICE = "apps/api"
_SIGNER_SERVICE = "services/purp-lighter-signer"
_SERVICE_ROOTS = (_API_SERVICE, _SIGNER_SERVICE)

_SHA40_RE = re.compile(r"[0-9a-fA-F]{40}")

# Alembic revision markers. Anchoring ``revision`` at line start avoids matching
# ``down_revision`` (which begins with ``down_``). Both PEP 526-annotated forms
# (``revision: str = "x"``, ``down_revision: Union[str, None] = "y"``) and the
# bare classic form must parse — the annotation (which may contain commas, e.g.
# ``Union[str, None]``) is skipped with ``(?::[^=\n]*)?`` up to the ``=``.
_REVISION_RE = re.compile(
    r'^revision\s*(?::[^=\n]*)?=\s*["\']([^"\']+)["\']', re.MULTILINE
)
# Captures the whole RHS of ``down_revision =`` so BOTH a single quoted parent
# and a tuple of parents (merge revisions, e.g. ``= ('a', 'b')``) are handled;
# the individual parent ids are extracted from the RHS below.
_DOWN_REVISION_RE = re.compile(
    r"^down_revision\s*(?::[^=\n]*)?=\s*(.+)$", re.MULTILINE
)


class AttestationError(Exception):
    """Raised with a sanitized, user-facing reason; maps to a nonzero exit."""

    def __init__(self, message: str, code: int = 1) -> None:
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------
# Canonical helpers loaded from the export archive (falling back to this repo).
# ---------------------------------------------------------------------------
def _load_module(path: Path, name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise AttestationError(f"cannot load {name} from {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_tree_sha256(export_dir: Path) -> Callable[[Path], tuple[str, int]]:
    """Return the canonical ``tree_sha256`` fn (export copy preferred)."""
    for base in (export_dir / "apps" / "api", REPO_ROOT / "apps" / "api"):
        candidate = base / "app" / "ops" / "artifact_hash.py"
        if candidate.is_file():
            module = _load_module(candidate, "_attest_artifact_hash")
            return module.tree_sha256
    raise AttestationError("app/ops/artifact_hash.py not found in export or repo")


def _load_scan(export_dir: Path) -> Any:
    """Return the no-paper scanner module (export copy preferred)."""
    for base in (export_dir, REPO_ROOT):
        candidate = base / "scripts" / "scan_active_no_paper.py"
        if candidate.is_file():
            return _load_module(candidate, "_attest_scan_active_no_paper")
    raise AttestationError("scripts/scan_active_no_paper.py not found in export or repo")


def _scanner_path(export_dir: Path) -> Path:
    for base in (export_dir, REPO_ROOT):
        candidate = base / "scripts" / "scan_active_no_paper.py"
        if candidate.is_file():
            return candidate
    raise AttestationError("scripts/scan_active_no_paper.py not found in export or repo")


# ---------------------------------------------------------------------------
# Attestation facts.
# ---------------------------------------------------------------------------
def _sha256_cr_stripped(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r", b"")).hexdigest()


def _find_migration_head(apps_api_dir: Path) -> str:
    """The single alembic head under ``apps/api/alembic/versions``.

    A head is a ``revision`` that is never referenced as a ``down_revision``.
    Exactly one head must exist (else the deployment migration target is
    ambiguous and attestation fails closed).
    """
    versions = apps_api_dir / "alembic" / "versions"
    if not versions.is_dir():
        raise AttestationError(f"alembic versions dir missing: {versions}")
    revisions: set[str] = set()
    referenced: set[str] = set()
    for path in sorted(versions.glob("*.py")):
        if path.name == "__init__.py":
            continue
        text = path.read_text(encoding="utf-8")
        rev_match = _REVISION_RE.search(text)
        if not rev_match:
            # Fail closed: a version file whose ``revision`` cannot be parsed
            # would silently fall out of the graph and can yield a WRONG head
            # (the ancestor of the unparsed revisions) rather than an error.
            raise AttestationError(
                f"cannot parse revision marker in alembic version file: {path.name}"
            )
        revisions.add(rev_match.group(1))
        for down_match in _DOWN_REVISION_RE.finditer(text):
            rhs = down_match.group(1)
            # ``down_revision`` may be None, a single quoted parent, or a tuple
            # of parents (merge points, e.g. ``('privy0001', 'live18…')``).
            # Extract every quoted revision id from the RHS.
            for part in re.findall(r"['\"]([^'\"]+)['\"]", rhs):
                referenced.add(part)
    heads = sorted(revisions - referenced)
    if len(heads) != 1:
        raise AttestationError(
            f"expected exactly one alembic head, found {len(heads)}"
        )
    return heads[0]


def _scan_export(export_dir: Path) -> tuple[int, int]:
    """Run the no-paper scan against the export archive. Returns (violations, files)."""
    scan = _load_scan(export_dir)
    violations, files_scanned = scan.scan_report(export_dir)
    return len(violations), int(files_scanned)


# ---------------------------------------------------------------------------
# Generate.
# ---------------------------------------------------------------------------
def _build_info(
    *,
    service_root: str,
    source_sha: str,
    tree: str,
    migration_head: Optional[str],
    violations: int,
    files_scanned: int,
    scanner_sha: str,
    timestamp: str,
) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "service_root": service_root,
        "source_git_sha": source_sha,
        "build_timestamp_utc": timestamp,
        "tree_sha256": tree,
        "migration_head": migration_head,
        "no_paper_active_violations": violations,
        "no_paper_files_scanned": files_scanned,
        "scanner_sha256": scanner_sha,
    }


def _write_build_info(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def generate(source_sha: str, export_dir: Path) -> int:
    if not _SHA40_RE.fullmatch(source_sha or ""):
        raise AttestationError("--source-sha must be a 40-char hex git sha", code=2)

    export_dir = export_dir.resolve()

    # 1. No-paper scan over the export archive (must be clean AND non-empty).
    violations, files_scanned = _scan_export(export_dir)
    if violations != 0:
        raise AttestationError(f"no-paper scan found {violations} active violation(s)")
    if files_scanned <= 0:
        raise AttestationError("no-paper scan inspected zero files (wrong export root?)")

    # 2. Canonical tree hash per service root (each must be non-empty).
    tree_sha256 = _load_tree_sha256(export_dir)
    trees: dict[str, str] = {}
    for service in _SERVICE_ROOTS:
        service_dir = export_dir / service
        tree, count = tree_sha256(service_dir)
        if count <= 0:
            raise AttestationError(f"{service}: artifact tree is empty (0 files)")
        trees[service] = tree

    # 3. Single alembic head (API only).
    migration_head = _find_migration_head(export_dir / _API_SERVICE)

    # 4. Scanner identity.
    scanner_sha = _sha256_cr_stripped(_scanner_path(export_dir))

    timestamp = (
        datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    )

    for service in _SERVICE_ROOTS:
        data = _build_info(
            service_root=service,
            source_sha=source_sha,
            tree=trees[service],
            migration_head=migration_head if service == _API_SERVICE else None,
            violations=violations,
            files_scanned=files_scanned,
            scanner_sha=scanner_sha,
            timestamp=timestamp,
        )
        _write_build_info(export_dir / service / "build_info.json", data)

    # Sanitized summary: shas + counts only (no paths carrying secrets).
    print(f"source_git_sha:  {source_sha[:8]}")
    print(f"migration_head:  {migration_head}")
    print(f"scanner_sha256:  {scanner_sha[:12]}")
    print(f"no_paper: 0 violations / {files_scanned} files scanned")
    for service in _SERVICE_ROOTS:
        print(f"tree_sha256[{service}]: {trees[service][:12]}")
    print("build_info.json written for: " + ", ".join(_SERVICE_ROOTS))
    return 0


# ---------------------------------------------------------------------------
# Verify (--check).
# ---------------------------------------------------------------------------
def check(export_dir: Path) -> int:
    export_dir = export_dir.resolve()
    tree_sha256 = _load_tree_sha256(export_dir)
    ok = True
    for service in _SERVICE_ROOTS:
        service_dir = export_dir / service
        info_path = service_dir / "build_info.json"
        if not info_path.is_file():
            print(f"FAIL {service}: build_info.json missing")
            ok = False
            continue
        try:
            data = json.loads(info_path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            print(f"FAIL {service}: build_info.json unreadable ({type(exc).__name__})")
            ok = False
            continue
        recorded = data.get("tree_sha256")
        if recorded is None:
            print(f"FAIL {service}: tree_sha256 is null (placeholder)")
            ok = False
            continue
        recomputed, count = tree_sha256(service_dir)
        if count <= 0:
            print(f"FAIL {service}: recomputed artifact tree is empty")
            ok = False
        elif recomputed != recorded:
            print(f"FAIL {service}: tree_sha256 mismatch ({recomputed[:12]} != {str(recorded)[:12]})")
            ok = False
        else:
            print(f"OK   {service}: tree_sha256 {recomputed[:12]} verified ({count} files)")
    if not ok:
        return 1
    print("attestation verified")
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Generate/verify build_info.json attestation.")
    parser.add_argument("--source-sha", help="40-char hex git sha of the exported source")
    parser.add_argument("--export-dir", required=True, help="path to the clean export archive")
    parser.add_argument("--check", action="store_true", help="verify an existing attestation")
    args = parser.parse_args(argv)

    export_dir = Path(args.export_dir)
    try:
        if args.check:
            return check(export_dir)
        if not args.source_sha:
            raise AttestationError("--source-sha is required in generate mode", code=2)
        return generate(args.source_sha, export_dir)
    except AttestationError as exc:
        sys.stderr.write(f"FAIL: {exc}\n")
        return exc.code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
