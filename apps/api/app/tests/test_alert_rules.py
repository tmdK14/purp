"""Phase 6 WS3 Task 7: local validation of the committed Prometheus alert
rules file (`apps/api/observability/alerts/purp.rules.yml`).

D5 (approved spec, docs/superpowers/specs/2026-07-25-phase6-ws3-observability
-design.md): committed alert rule files are "syntax-validated locally
(`promtool check rules` when available, else a YAML+PromQL structural
validator committed as a test)". No external scraper, Alertmanager, or
paging integration is exercised anywhere in this suite -- it only proves the
committed file is well-formed and every metric name it references actually
exists in the `/metrics` catalog (`app/v1/observability/metrics.py`).

This module runs ONE of two validation paths and reports which one ran:
  1. `promtool check rules <file>` if `promtool` is on PATH (a real
     Prometheus binary syntax check).
  2. Otherwise, a structural validator (this file) that checks: valid YAML;
     the `groups[].rules[]` shape; every rule has a non-empty `alert`,
     `expr`, `for`, `labels.severity` in {warning, critical}, and
     `annotations.summary`/`description`/`runbook_url`; and every
     `purp_*` token referenced in every rule's `expr` is a name the metrics
     registry actually exposes.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

RULES_FILE = (
    Path(__file__).resolve().parents[2] / "observability" / "alerts" / "purp.rules.yml"
)

_ALLOWED_SEVERITIES = {"warning", "critical"}

#: Matches any `purp_...` PromQL identifier token (metric name), stopping at
#: a `{` (label selector), whitespace, or an operator/punctuation character.
_METRIC_TOKEN_RE = re.compile(r"\bpurp_[a-zA-Z0-9_]*\b")


def _load_rules_document() -> dict[str, Any]:
    assert RULES_FILE.exists(), f"alert rules file not found: {RULES_FILE}"
    with RULES_FILE.open("r", encoding="utf-8") as handle:
        document = yaml.safe_load(handle)
    assert isinstance(document, dict), "rules file must parse to a YAML mapping"
    return document


def _iter_rules(document: dict[str, Any]):
    groups = document.get("groups")
    assert isinstance(groups, list) and groups, "rules file must define a non-empty 'groups' list"
    for group in groups:
        assert isinstance(group, dict), "each group must be a mapping"
        assert group.get("name"), "each group must have a non-empty 'name'"
        rules = group.get("rules")
        assert isinstance(rules, list) and rules, f"group {group.get('name')!r} must have rules"
        for rule in rules:
            assert isinstance(rule, dict), "each rule must be a mapping"
            yield rule


def _registered_metric_names() -> set[str]:
    """Return every metric name the `/metrics` exposition can actually emit.

    Imports the real metrics catalog module, exercises every collector with
    at least one observation (mirroring `test_metrics_cardinality.py`'s
    approach) so every family's exposed sample name (including the `_total`
    suffix Prometheus client appends to counters) appears in `.collect()`,
    then returns the union of every family name and every sample name seen.
    This is the authoritative "what name can legitimately appear in a
    PromQL expression against this registry" set -- no name is hand-copied
    or guessed.
    """
    from app.v1.observability import metrics as obs_metrics
    from app.v1.risk.rules import RULES

    obs_metrics.reset_metrics()
    try:
        obs_metrics.HTTP_REQUESTS_TOTAL.labels(
            endpoint_group="other", status_class="2xx", error_code="none"
        ).inc()
        obs_metrics.HTTP_REQUEST_DURATION_SECONDS.labels(endpoint_group="other").observe(0.01)
        obs_metrics.AUTH_FAILURES_TOTAL.labels(kind="wallet").inc()
        obs_metrics.ADMIN_AUTH_FAILURES_TOTAL.labels(principal_type="none").inc()
        obs_metrics.RATE_LIMIT_REJECTIONS_TOTAL.labels(scope="runtime").inc()
        obs_metrics.RUNTIME_HEARTBEATS_TOTAL.labels(result="success").inc()
        obs_metrics.RUNTIME_HEARTBEAT_STALE_AGENTS.set(0)
        obs_metrics.INTENTS_TOTAL.labels(result="approved").inc()
        obs_metrics.INTENT_REJECTIONS_TOTAL.labels(error_code="none").inc()
        obs_metrics.PAPER_ORDERS_TOTAL.labels(fill_status="filled").inc()
        obs_metrics.PAPER_FILLS_TOTAL.labels(result="success").inc()
        obs_metrics.EXECUTION_FAILURES_TOTAL.labels(result="failure").inc()
        obs_metrics.observe_risk_rule(RULES[0][0], 0.001)
        obs_metrics.DEPOSITS_TOTAL.labels(result="success").inc()
        obs_metrics.WITHDRAWALS_TOTAL.labels(result="success").inc()
        obs_metrics.NAV_UNAVAILABLE_TOTAL.inc()
        obs_metrics.ACCOUNTING_INVARIANT_FAILURES_TOTAL.inc()
        obs_metrics.RECONCILIATION_MISMATCH_TOTAL.inc()
        obs_metrics.FEE_FAILURES_TOTAL.inc()
        obs_metrics.JOB_RUNS_TOTAL.labels(job="vault_accounting", result="success").inc()
        obs_metrics.JOB_DURATION_SECONDS.labels(job="vault_accounting").observe(0.01)
        obs_metrics.JOB_LAST_SUCCESS_TIMESTAMP.labels(job="vault_accounting").set(0)
        obs_metrics.MARKETPLACE_REFRESH_TIMESTAMP.set(0)
        obs_metrics.SSE_CONNECTIONS.set(0)
        obs_metrics.SSE_ERRORS_TOTAL.inc()
        obs_metrics.DB_ERRORS_TOTAL.labels(op="read").inc()

        names: set[str] = set()
        for family in obs_metrics.REGISTRY.collect():
            names.add(family.name)
            for sample in family.samples:
                names.add(sample.name)
        return names
    finally:
        obs_metrics.reset_metrics()


def _metric_tokens_in(expr: str) -> set[str]:
    return set(_METRIC_TOKEN_RE.findall(expr))


# ---------------------------------------------------------------------------
# Path selection: promtool if present, else the structural validator below.
# ---------------------------------------------------------------------------

_PROMTOOL_PATH = shutil.which("promtool")


@pytest.mark.skipif(_PROMTOOL_PATH is None, reason="promtool not on PATH -- structural path used")
def test_promtool_check_rules_passes():
    """VALIDATION PATH: promtool (only runs when promtool is on PATH)."""
    result = subprocess.run(
        [_PROMTOOL_PATH, "check", "rules", str(RULES_FILE)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, (
        f"promtool check rules failed (rc={result.returncode}):\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )


def test_rules_file_is_valid_yaml_with_groups_and_rules_shape():
    """STRUCTURAL VALIDATION PATH (always runs regardless of promtool)."""
    document = _load_rules_document()
    rule_count = sum(1 for _ in _iter_rules(document))
    assert rule_count >= 10, f"expected at least 10 alerting rules, found {rule_count}"


def test_every_rule_has_the_required_fields_and_a_valid_severity():
    document = _load_rules_document()
    for rule in _iter_rules(document):
        alert_name = rule.get("alert")
        assert alert_name and isinstance(alert_name, str), f"rule missing non-empty 'alert': {rule}"

        expr = rule.get("expr")
        assert expr and isinstance(expr, str), f"{alert_name}: missing non-empty 'expr'"

        duration = rule.get("for")
        assert duration is not None and str(duration).strip() != "", (
            f"{alert_name}: missing 'for' duration"
        )

        labels = rule.get("labels") or {}
        severity = labels.get("severity")
        assert severity in _ALLOWED_SEVERITIES, (
            f"{alert_name}: labels.severity={severity!r} must be one of {_ALLOWED_SEVERITIES}"
        )

        annotations = rule.get("annotations") or {}
        summary = annotations.get("summary")
        description = annotations.get("description")
        runbook_url = annotations.get("runbook_url")
        assert summary and isinstance(summary, str), f"{alert_name}: missing annotations.summary"
        assert description and isinstance(description, str), (
            f"{alert_name}: missing annotations.description"
        )
        assert runbook_url and isinstance(runbook_url, str), (
            f"{alert_name}: missing annotations.runbook_url"
        )
        assert runbook_url.startswith("docs/v1/"), (
            f"{alert_name}: runbook_url {runbook_url!r} must point under docs/v1/"
        )


def test_every_rule_has_a_stable_dedup_grouping_beyond_bare_alertname():
    """Every rule either carries a bounded static grouping label (e.g.
    `component`) alongside `severity`, or its PromQL naturally preserves a
    bounded metric label (e.g. `job=`, `by (endpoint_group)`), so repeated
    firings dedupe on `alertname` + a stable bounded label rather than
    `alertname` alone."""
    document = _load_rules_document()
    for rule in _iter_rules(document):
        labels = rule.get("labels") or {}
        expr = rule.get("expr", "")
        has_static_grouping_label = any(key != "severity" for key in labels)
        has_promql_label_grouping = bool(
            re.search(r'\{[^}]*\w+\s*=\s*"[^"]+"', expr) or re.search(r"\bby\s*\(", expr)
        )
        assert has_static_grouping_label or has_promql_label_grouping, (
            f"{rule.get('alert')}: no stable dedup grouping label found "
            "(neither a static labels.* key beyond severity, nor a bounded "
            "PromQL label selector/`by(...)` grouping)"
        )


def test_every_metric_name_referenced_in_every_expr_exists_in_the_metrics_catalog():
    document = _load_rules_document()
    valid_names = _registered_metric_names()
    assert valid_names, "expected at least one registered metric name"

    for rule in _iter_rules(document):
        expr = rule.get("expr", "")
        tokens = _metric_tokens_in(expr)
        assert tokens, f"{rule.get('alert')}: expr referenced no purp_* metric token: {expr!r}"
        for token in tokens:
            assert token in valid_names, (
                f"{rule.get('alert')}: expr references {token!r}, which is not a "
                f"registered metric name (checked against {sorted(valid_names)})"
            )


def test_elevated_api_5xx_is_split_into_a_warning_and_a_critical_rule():
    document = _load_rules_document()
    rules_by_name = {rule.get("alert"): rule for rule in _iter_rules(document)}

    warning_rule = rules_by_name.get("ElevatedApi5xxWarning")
    critical_rule = rules_by_name.get("ElevatedApi5xxCritical")
    assert warning_rule is not None, "expected an ElevatedApi5xxWarning rule"
    assert critical_rule is not None, "expected an ElevatedApi5xxCritical rule"
    assert warning_rule["labels"]["severity"] == "warning"
    assert critical_rule["labels"]["severity"] == "critical"

    # The two thresholds must actually differ, with critical stricter (higher).
    warning_threshold = float(re.search(r">\s*([\d.]+)", warning_rule["expr"]).group(1))
    critical_threshold = float(re.search(r">\s*([\d.]+)", critical_rule["expr"]).group(1))
    assert critical_threshold > warning_threshold


def test_the_nine_spec_alerts_are_all_present():
    document = _load_rules_document()
    alert_names = {rule.get("alert") for rule in _iter_rules(document)}
    expected = {
        "AccountingInvariantFailure",
        "ReconciliationMismatch",
        "NavUnavailableElevated",
        "VaultAccountingJobDelayed",
        "RuntimeHeartbeatStale",
        "ElevatedApi5xxWarning",
        "ElevatedApi5xxCritical",
        "MarketplaceDataStale",
        "RepeatedAdminAuthFailures",
        "DatabaseErrors",
    }
    missing = expected - alert_names
    assert not missing, f"missing expected alerts: {missing}"


def test_validation_path_disclosed():
    """Non-assertive marker test: records which validation path is active in
    this environment (promtool vs. structural-only) so CI/reviewer output is
    explicit about what was actually checked."""
    if _PROMTOOL_PATH is not None:
        print(f"VALIDATION PATH: promtool ({_PROMTOOL_PATH})")
    else:
        print("VALIDATION PATH: structural + metric-name cross-check (promtool not on PATH)")
