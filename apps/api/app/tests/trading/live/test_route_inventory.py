"""Plan 5 route-inventory guard: every mutating /v1/live route must declare
Idempotency-Key, expose no ORM/secret schema, and use stable typed errors."""
from __future__ import annotations

import pytest

import app.main as main_module

_MUTATING = {"post", "put", "patch", "delete"}
# Purely-read side effects that are safe without a key would be exempted here;
# there are none today (all /v1/live mutations require a key).
_EXEMPT: set[tuple[str, str]] = set()


@pytest.fixture(scope="module")
def openapi():
    return main_module.app.openapi()


def _live_ops(document):
    for path, item in document["paths"].items():
        if not path.startswith("/v1/live"):
            continue
        for method, op in item.items():
            if method in _MUTATING:
                yield path, method, op


def test_every_mutating_live_route_declares_idempotency_key(openapi):
    offenders = []
    for path, method, op in _live_ops(openapi):
        if (path, method) in _EXEMPT:
            continue
        params = op.get("parameters", [])
        has_key = any(
            p.get("in") == "header" and p.get("name") == "Idempotency-Key" for p in params
        )
        if not has_key:
            offenders.append(f"{method.upper()} {path}")
    assert not offenders, f"mutating /v1/live routes missing Idempotency-Key: {offenders}"


def test_no_forbidden_schema_names_are_exposed(openapi):
    # Signer/KMS/wrapped-credential/fencing internals must never appear in the
    # public contract's component schemas.
    schemas = openapi.get("components", {}).get("schemas", {})
    forbidden = {
        "WrappedCredentialRef", "SignerDecisionRecord", "SigningRequestRecord",
        "SignerPolicy", "AgentWorkflowLock", "RiskEvaluationRecord",
    }
    leaked = forbidden & set(schemas)
    assert not leaked, f"forbidden internal schemas exposed: {sorted(leaked)}"


def test_live_routes_are_tagged_live(openapi):
    for path, method, op in _live_ops(openapi):
        tags = op.get("tags", [])
        assert any(t.startswith("live") for t in tags), f"{method} {path} not tagged live*"
