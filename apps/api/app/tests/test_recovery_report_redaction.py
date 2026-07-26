"""Redaction is binding: the default (redacted) report must never carry a full
wallet address or an investor-sensitive raw amount, while the protected
(unredacted) report keeps full detail. In both shapes the actionable,
non-sensitive fields survive.
"""
from __future__ import annotations

from app.v1.recovery.integrity import (
    Finding,
    IntegrityReport,
    Severity,
    SEVERITY_CATALOG,
    SCOPE_CATALOG,
)
from app.v1.recovery.report import (
    _contains_wallet_address,
    _redact_value,
    build_report,
)


WALLET = "0x" + "ab" * 20  # a full 0x-prefixed 40-hex address
AMOUNT = "1234567.890000000000000000"


def _crafted_finding() -> Finding:
    code = "LEDGER_UNBALANCED"
    return Finding(
        code=code,
        severity=SEVERITY_CATALOG[code],
        scope=SCOPE_CATALOG[code],
        target={"kind": "wallet", "id": WALLET},
        expected=AMOUNT,
        actual=f"balance {AMOUNT} at wallet {WALLET}",
        recommended_action="rebuild the derived cash_balance from the ledger",
    )


def _report_with(finding: Finding) -> IntegrityReport:
    return IntegrityReport(
        findings=[finding],
        counts_by_severity={"critical": 1, "high": 0, "medium": 0, "low": 0, "info": 0},
        checks_run=["LEDGER_UNBALANCED"],
        duration_ms=1.0,
        ok=False,
    )


def test_redacted_report_hides_wallet_and_amount():
    report = _report_with(_crafted_finding())
    rendered = build_report(report, redacted=True)
    finding = rendered["findings"][0]

    # No full wallet address survives anywhere in the finding's sensitive fields.
    assert not _contains_wallet_address(finding["expected"])
    assert not _contains_wallet_address(finding["actual"])
    assert not _contains_wallet_address(str(finding["target"]["id"]))
    assert WALLET not in str(finding)

    # The raw amount magnitude is gone.
    assert "1234567" not in finding["expected"]
    assert "1234567" not in finding["actual"]


def test_redacted_report_keeps_actionable_fields():
    finding = _crafted_finding()
    rendered = build_report(_report_with(finding), redacted=True)["findings"][0]

    assert rendered["code"] == "LEDGER_UNBALANCED"
    assert rendered["severity"] == Severity.critical.value
    assert rendered["scope"] == SCOPE_CATALOG["LEDGER_UNBALANCED"]
    assert rendered["target"]["kind"] == "wallet"
    assert rendered["recommended_action"] == finding.recommended_action


def test_unredacted_report_keeps_full_detail():
    finding = _crafted_finding()
    rendered = build_report(_report_with(finding), redacted=False)["findings"][0]

    assert rendered["expected"] == AMOUNT
    assert WALLET in rendered["actual"]
    assert rendered["target"]["id"] == WALLET
    assert rendered["code"] == "LEDGER_UNBALANCED"
    assert rendered["severity"] == Severity.critical.value


def test_redact_value_removes_bare_wallet_address():
    assert not _contains_wallet_address(_redact_value(WALLET))
    assert not _contains_wallet_address(_redact_value(f"from {WALLET} amount {AMOUNT}"))


def test_report_summary_fields_are_present_in_both_shapes():
    report = _report_with(_crafted_finding())
    for redacted in (True, False):
        rendered = build_report(report, redacted=redacted)
        assert rendered["ok"] is False
        assert rendered["counts_by_severity"]["critical"] == 1
        assert rendered["checks_run"] == ["LEDGER_UNBALANCED"]
        assert rendered["duration_ms"] == 1.0
        assert "generated_at" in rendered
