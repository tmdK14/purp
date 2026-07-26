"""JSON-serializable rendering of an ``IntegrityReport`` with binding redaction.

Two audiences, two shapes:

* ``build_report(report, redacted=True)`` is the default for general and logged
  output. It MUST NOT leak secrets, full wallet addresses, or investor-sensitive
  raw amounts: the numeric magnitudes in ``expected``/``actual`` and any
  address-like or id-like sensitive string are replaced with coarse
  placeholders. The non-sensitive fields (code, severity, scope, target.kind,
  recommended_action) are always kept so a redacted report is still actionable.
* ``build_report(report, redacted=False)`` is the protected report file and
  carries full detail.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from .integrity import Finding, IntegrityReport, Severity


# A 0x-prefixed 40-hex wallet address. This exact shape is what the redaction
# guarantee is stated against: no such token may survive redaction.
_WALLET_RE = re.compile(r"0x[0-9a-fA-F]{40}")
# Any other 0x-prefixed hex blob (shorter/longer keys, tx hashes) is coarsened
# too, so redaction is not defeated by an off-by-one-length address-like token.
_HEX_BLOB_RE = re.compile(r"0x[0-9a-fA-F]{6,}")
# A numeric magnitude (optionally signed, grouped, and/or fractional). Redacting
# these keeps investor-sensitive raw amounts out of the general/logged report.
_NUMBER_RE = re.compile(r"-?\d[\d,]*(?:\.\d+)?")

_REDACTED = "<redacted>"
_REDACTED_ADDRESS = "<redacted-address>"


def _redact_value(value: str) -> str:
    """Coarsen a free-form string for the redacted report.

    Removes wallet/address-like hex tokens first (so their hex digits are never
    themselves mistaken for a number), then replaces any remaining numeric
    magnitude with a placeholder. Non-numeric prose (e.g. "processing",
    "no matching audit event") passes through unchanged.
    """
    if value is None:
        return value
    text = str(value)
    text = _WALLET_RE.sub(_REDACTED_ADDRESS, text)
    text = _HEX_BLOB_RE.sub(_REDACTED_ADDRESS, text)
    text = _NUMBER_RE.sub(_REDACTED, text)
    return text


def _contains_wallet_address(value: str) -> bool:
    """True if a full 0x-prefixed 40-hex wallet address survives in ``value``."""
    return bool(_WALLET_RE.search("" if value is None else str(value)))


def _redact_target(target: dict) -> dict:
    """Keep ``kind``; redact an id only when it is an address-like string.

    Integer row ids are non-sensitive and kept (they are useful and reference
    nothing outside the database). A string id that looks like an address/hex
    blob is coarsened.
    """
    kind = target.get("kind")
    target_id = target.get("id")
    if isinstance(target_id, str):
        redacted_id = _redact_value(target_id)
    else:
        redacted_id = target_id
    return {"kind": kind, "id": redacted_id}


def _finding_dict(finding: Finding, *, redacted: bool) -> dict:
    severity = (
        finding.severity.value
        if isinstance(finding.severity, Severity)
        else str(finding.severity)
    )
    if redacted:
        return {
            "code": finding.code,
            "severity": severity,
            "scope": finding.scope,
            "target": _redact_target(finding.target),
            "expected": _redact_value(finding.expected),
            "actual": _redact_value(finding.actual),
            "recommended_action": finding.recommended_action,
        }
    return {
        "code": finding.code,
        "severity": severity,
        "scope": finding.scope,
        "target": {"kind": finding.target.get("kind"), "id": finding.target.get("id")},
        "expected": finding.expected,
        "actual": finding.actual,
        "recommended_action": finding.recommended_action,
    }


def build_report(report: IntegrityReport, *, redacted: bool) -> dict:
    """Render ``report`` as a JSON-serializable dict.

    When ``redacted`` is True the finding detail is coarsened per the module
    docstring; the summary fields (ok, counts, checks_run, duration) are never
    sensitive and are always included verbatim.
    """
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "ok": report.ok,
        "counts_by_severity": dict(report.counts_by_severity),
        "checks_run": list(report.checks_run),
        "duration_ms": report.duration_ms,
        "findings": [_finding_dict(f, redacted=redacted) for f in report.findings],
    }
