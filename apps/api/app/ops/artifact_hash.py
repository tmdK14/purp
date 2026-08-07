"""Canonical deployed-artifact tree hash (purp-build-info/v1).

ONE algorithm, used by every producer and verifier of ``build_info.json``:

* ``scripts/make_build_attestation.py`` records ``tree_sha256`` into the
  deployment archive at deploy time;
* the API ``/health/build`` surface recomputes the hash of the running
  container's ``app/`` tree and reports whether it matches;
* the readiness command verifies the attestation against the deployed artifact.

Algorithm (fixed — changing it breaks every recorded attestation):

    for each file matching ``app/**/*.py`` under ``service_root``,
    sorted by POSIX-style relative path:
        line = f"{sha256(file_bytes with all CR (0x0D) bytes removed).hexdigest()}  {posix_relpath}\n"
    tree_sha256 = sha256(utf-8 concatenation of all lines).hexdigest()

CR bytes are stripped before hashing so the hash is invariant to the CRLF
re-encoding introduced by ``git archive`` on Windows (``core.autocrlf=true``) —
the same normalization used to prove artifact provenance for the 2026-08-05
staging deployment. Paths are relative to ``service_root`` and always start
with ``app/``.

This module reads only source files. It never touches configuration, the
database, the network, or any secret.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

__all__ = ["iter_app_py_files", "manifest_lines", "tree_sha256"]


def iter_app_py_files(service_root: Path) -> list[Path]:
    """Every ``app/**/*.py`` under ``service_root``, sorted by POSIX relpath."""
    app_dir = Path(service_root) / "app"
    if not app_dir.is_dir():
        return []
    files = [p for p in app_dir.rglob("*.py") if p.is_file()]
    files.sort(key=lambda p: p.relative_to(service_root).as_posix())
    return files


def manifest_lines(service_root: Path) -> list[str]:
    """One ``"<sha256>  <posix_relpath>\n"`` line per file (CR-normalized)."""
    root = Path(service_root)
    lines: list[str] = []
    for path in iter_app_py_files(root):
        digest = hashlib.sha256(path.read_bytes().replace(b"\r", b"")).hexdigest()
        lines.append(f"{digest}  {path.relative_to(root).as_posix()}\n")
    return lines


def tree_sha256(service_root: Path) -> tuple[str, int]:
    """Return ``(tree_sha256_hex, file_count)`` for ``service_root``.

    ``file_count`` lets callers fail closed on an empty/misplaced tree: a hash
    over zero files is well-defined but never acceptable as an attestation.
    """
    lines = manifest_lines(Path(service_root))
    digest = hashlib.sha256("".join(lines).encode("utf-8")).hexdigest()
    return digest, len(lines)
