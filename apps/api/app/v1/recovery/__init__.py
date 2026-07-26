"""Phase 6 WS4: purely read-only recovery integrity suite.

Every function reachable from this package only ever *reads* domain and
accounting state -- it never writes, mutates, deletes, or calls a function that
writes. It reuses the WS2 read-only diagnostics
(``reconciliation_diagnostics``) and the pure per-check helpers in
``vaults/invariants`` and adds a handful of new read-only checks, producing
machine-readable ``Finding`` objects a later restore-verify step can point at
any freshly restored ``Session``.
"""
from __future__ import annotations

from .integrity import (
    SCOPE_CATALOG,
    SEVERITY_CATALOG,
    Finding,
    IntegrityReport,
    Severity,
    run_integrity,
)
from .report import build_report

__all__ = [
    "SCOPE_CATALOG",
    "SEVERITY_CATALOG",
    "Finding",
    "IntegrityReport",
    "Severity",
    "run_integrity",
    "build_report",
]
