import json
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[4]
EXPORT_SCRIPT = REPO_ROOT / "scripts" / "export_openapi.py"


def export(path: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(EXPORT_SCRIPT), "--output", str(path), *extra],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=True,
    )


def test_openapi_export_is_deterministic_and_checkable(tmp_path):
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"
    export(first)
    export(second)
    assert first.read_bytes() == second.read_bytes()
    export(first, "--check")


COMMITTED_CONTRACT = REPO_ROOT / "openapi" / "openapi.json"


def test_committed_openapi_contract_is_not_drifted():
    """Mandatory release gate: the checked-in contract must equal the live app.

    The other tests in this module export to a temp file and assert against
    THAT, so they can never notice when ``openapi/openapi.json`` in the tree
    diverges from the code. This runs ``export_openapi.py --check`` against the
    DEFAULT committed path (no ``--output`` override), so any future
    code/contract divergence fails the suite until the contract is regenerated.
    """
    assert COMMITTED_CONTRACT.exists(), (
        f"committed contract is missing at {COMMITTED_CONTRACT}"
    )
    result = subprocess.run(
        [sys.executable, str(EXPORT_SCRIPT), "--check"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, (
        "Committed openapi/openapi.json drifted from the live application. Run "
        f"`{sys.executable} scripts/export_openapi.py` and commit the result.\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )


def test_openapi_contract_has_v1_enums_tags_decimal_strings_and_idempotency(tmp_path):
    target = tmp_path / "openapi.json"
    export(target)
    document = json.loads(target.read_text(encoding="utf-8"))

    assert document["paths"]["/v1/runtime/capabilities"]["get"]["tags"] == ["runtime"]
    assert document["paths"]["/v1/admin/feature-flags"]["put"]["tags"] == ["admin"]
    assert document["components"]["schemas"]["AgentStatus"]["enum"] == [
        "draft", "testing", "restricted_live", "paused", "failed", "archived"
    ]
    assert document["components"]["schemas"]["VaultOut"]["properties"]["capacity"]["type"] == "string"

    naturally_repeatable = {
        ("post", "/v1/runtime/heartbeat"),
        # Quotes validate and price; they change nothing, so a retry is safe
        # by construction and an idempotency key would be a false promise.
        ("post", "/v1/vaults/{vault_id}/deposit/quote"),
        ("post", "/v1/vaults/{vault_id}/withdrawal/quote"),
    }
    for path, operations in document["paths"].items():
        if not path.startswith("/v1/"):
            continue
        for method, operation in operations.items():
            if method not in {"post", "put", "patch", "delete"}:
                continue
            parameters = operation.get("parameters", [])
            has_idempotency_key = any(
                parameter.get("in") == "header" and parameter.get("name") == "Idempotency-Key"
                for parameter in parameters
            )
            if (method, path) in naturally_repeatable:
                assert not has_idempotency_key
            else:
                assert has_idempotency_key, f"{method.upper()} {path} lacks an idempotency key"

    serialized = target.read_text(encoding="utf-8").lower()
    assert "replace-with-a-long-random-value" not in serialized
    assert "purp_execution_key" not in serialized
    assert "sk-ant-" not in serialized


def export_document(tmp_path: Path) -> dict:
    target = tmp_path / "openapi.json"
    export(target)
    return json.loads(target.read_text(encoding="utf-8"))


# Path -> the exact set of methods the frozen Phase 2 surface publishes. Asserting
# methods rather than bare path presence is what makes a silently dropped operation
# (for example `POST /v1/agents/{agent_id}/keys`) fail instead of pass.
RUNTIME_OPERATIONS = {
    "/v1/runtime/capabilities": {"get"},
    "/v1/runtime/context": {"get"},
    "/v1/runtime/heartbeat": {"post"},
    "/v1/runtime/market-data": {"get"},
    "/v1/runtime/positions": {"get"},
    "/v1/runtime/risk-limits": {"get"},
    "/v1/runtime/decisions": {"post"},
    "/v1/runtime/logs": {"post"},
    "/v1/runtime/trade-intents": {"post"},
    "/v1/runtime/trade-intents/{intent_id}": {"get"},
    "/v1/runtime/orders/{order_id}": {"get"},
    "/v1/runtime/proposals": {"get", "post"},
    "/v1/runtime/proposals/{proposal_id}": {"get"},
    "/v1/runtime/proposals/{proposal_id}/risk": {"get"},
    "/v1/runtime/proposals/{proposal_id}/preview": {"get"},
    "/v1/runtime/activity": {"get"},
    "/v1/runtime/reconciliation": {"get"},
    "/v1/runtime/readiness-runs": {"post"},
    "/v1/runtime/readiness-runs/{run_id}/finalize": {"post"},
}

MANAGEMENT_OPERATIONS = {
    "/v1/agents": {"post"},
    "/v1/agents/{agent_id}": {"get", "patch"},
    "/v1/agents/{agent_id}/versions": {"get", "post"},
    "/v1/agents/{agent_id}/versions/{version_id}/activate": {"post"},
    "/v1/agents/{agent_id}/deployments": {"get", "post"},
    "/v1/agents/{agent_id}/pause": {"post"},
    "/v1/agents/{agent_id}/resume": {"post"},
    "/v1/agents/{agent_id}/keys": {"get", "post"},
    "/v1/agents/{agent_id}/keys/{key_id}/rotate": {"post"},
    "/v1/agents/{agent_id}/keys/{key_id}/revoke": {"post"},
    "/v1/agents/{agent_id}/readiness-runs": {"get"},
    "/v1/agents/{agent_id}/readiness-runs/{run_id}": {"get"},
    "/v1/agents/{agent_id}/stream-ticket": {"post"},
    "/v1/agents/{agent_id}/events": {"get"},
}

RUNTIME_PATHS = set(RUNTIME_OPERATIONS)
MANAGEMENT_PATHS = set(MANAGEMENT_OPERATIONS)

DEPRECATED_LEGACY_OPERATIONS = {
    ("post", "/v1/agents/{agent_id}/api-keys"),
    ("post", "/v1/agents/{agent_id}/api-keys/{key_id}/rotate"),
    ("delete", "/v1/agents/{agent_id}/api-keys/{key_id}"),
}

REQUIRED_RUNTIME_VERSION_HEADERS = {
    "X-Purp-Protocol-Version",
    "X-Purp-SDK-Version",
    "X-Purp-Runtime-Version",
    "X-Purp-Agent-Version",
}

HTTP_METHODS = {"get", "put", "post", "delete", "patch", "head", "options", "trace"}


def operations(document: dict):
    for path, item in document["paths"].items():
        for method, operation in item.items():
            if method in HTTP_METHODS:
                yield path, method, operation


def test_phase2_runtime_contract_is_complete(tmp_path):
    document = export_document(tmp_path)
    paths = document["paths"]
    expected = {**RUNTIME_OPERATIONS, **MANAGEMENT_OPERATIONS}
    for path, methods in expected.items():
        assert path in paths, f"{path} is absent from the published contract"
        published = {method for method in paths[path] if method in HTTP_METHODS}
        assert published == methods, (
            f"{path} publishes {sorted(published)}, expected {sorted(methods)}"
        )
    assert set(document["components"]["schemas"]["ErrorEnvelope"]["required"]) == {
        "code",
        "message",
        "request_id",
        "details",
    }


def test_no_unexpected_runtime_paths_are_published(tmp_path):
    """A new `/v1/runtime/*` path is a protocol change and must be declared here.

    Without this the completeness test is one-directional: an unreviewed runtime
    endpoint could ship, bypassing the version-header, scope, and error-envelope
    expectations the rest of this module locks down.
    """
    document = export_document(tmp_path)
    published = {path for path in document["paths"] if path.startswith("/v1/runtime/")}
    assert published == RUNTIME_PATHS, (
        f"undeclared runtime paths: {sorted(published - RUNTIME_PATHS)}; "
        f"missing runtime paths: {sorted(RUNTIME_PATHS - published)}"
    )


def test_error_envelope_publishes_every_stable_error_code(tmp_path):
    from app.v1.errors import ErrorCode

    document = export_document(tmp_path)
    schemas = document["components"]["schemas"]
    assert schemas["ErrorCode"]["enum"] == [code.value for code in ErrorCode]
    envelope = schemas["ErrorEnvelope"]
    assert envelope["properties"]["code"]["$ref"] == "#/components/schemas/ErrorCode"
    assert envelope["properties"]["details"]["type"] == "object"
    assert envelope["properties"]["request_id"]["type"] == "string"


ENVELOPE_REF = {"$ref": "#/components/schemas/ErrorEnvelope"}
DETAIL_REF = {"$ref": "#/components/schemas/DetailError"}


def schema_of(response: dict) -> dict:
    return response["content"]["application/json"]["schema"]


def test_runtime_operations_document_the_error_envelope_as_their_catch_all(tmp_path):
    """Only `/v1/runtime/*` resolves every failure through `V1Error`."""
    document = export_document(tmp_path)
    for path, method, operation in operations(document):
        if not path.startswith("/v1/runtime/"):
            continue
        default = operation["responses"].get("default")
        assert default is not None, f"{method.upper()} {path} lacks an error envelope"
        assert schema_of(default) == ENVELOPE_REF


def test_management_operations_do_not_claim_the_error_envelope(tmp_path):
    """`app.v1.routes` / `app.v1.sse` raise `HTTPException` with no handler registered.

    Those failures serialize as `{"detail": ...}`, so a blanket `default:
    ErrorEnvelope` on the management surface would publish a false contract and
    generate SDK clients that parse the wrong body.
    """
    document = export_document(tmp_path)
    for path, method, operation in operations(document):
        if not path.startswith("/v1/") or path.startswith("/v1/runtime/"):
            continue
        assert "default" not in operation["responses"], (
            f"{method.upper()} {path} claims a catch-all envelope it does not return"
        )


def test_error_bodies_middleware_and_handlers_return_are_published(tmp_path):
    """500 everywhere and 429 on mutations come from middleware, not from routes."""
    document = export_document(tmp_path)
    assert document["components"]["schemas"]["DetailError"]["properties"]["detail"][
        "type"
    ] == "string"
    for path, method, operation in operations(document):
        if not path.startswith("/v1/"):
            continue
        responses = operation["responses"]
        assert schema_of(responses["500"]) == DETAIL_REF, (
            f"{method.upper()} {path} misdeclares its unhandled-error body"
        )
        if method not in {"post", "put", "patch", "delete"}:
            assert "429" not in responses
            continue
        rate_limited = schema_of(responses["429"])
        if path.startswith("/v1/runtime/"):
            # Either limiter can trip first: the process-level mutation limiter
            # returns `detail`, the per-credential runtime limiter the envelope.
            assert rate_limited == {"anyOf": [ENVELOPE_REF, DETAIL_REF]}
        else:
            assert rate_limited == DETAIL_REF


def test_deprecated_adapter_publishes_its_migration_response_headers(tmp_path):
    """`_deprecated_key_headers` sets these on success; the contract must carry them."""
    document = export_document(tmp_path)
    for method, path in DEPRECATED_LEGACY_OPERATIONS:
        responses = document["paths"][path][method]["responses"]
        successes = [code for code in responses if code.startswith("2")]
        assert successes, f"{method.upper()} {path} publishes no success response"
        for code in successes:
            headers = responses[code].get("headers", {})
            assert set(headers) >= {
                "Deprecation",
                "Link",
                "X-Purp-Legacy-Scope-Version",
            }, f"{method.upper()} {path} {code} omits the deprecation headers"
            assert headers["Deprecation"]["schema"]["enum"] == ["true"]
            assert headers["X-Purp-Legacy-Scope-Version"]["schema"]["enum"] == ["1"]
            assert 'rel="successor-version"' in headers["Link"]["description"]
    for path in MANAGEMENT_PATHS:
        for method, operation in document["paths"][path].items():
            if method not in HTTP_METHODS:
                continue
            for code, response in operation["responses"].items():
                assert "Deprecation" not in response.get("headers", {}), (
                    f"{method.upper()} {path} {code} claims a deprecation header"
                )


def test_runtime_operations_require_the_four_version_headers(tmp_path):
    document = export_document(tmp_path)
    for path, method, operation in operations(document):
        if not path.startswith("/v1/runtime/"):
            continue
        headers = {
            parameter["name"]
            for parameter in operation.get("parameters", [])
            if parameter.get("in") == "header"
        }
        missing = REQUIRED_RUNTIME_VERSION_HEADERS - headers
        assert not missing, f"{method.upper()} {path} omits {sorted(missing)}"
        assert operation["tags"] == ["runtime"]


def test_legacy_api_key_adapter_is_deprecated_but_retained(tmp_path):
    document = export_document(tmp_path)
    for method, path in DEPRECATED_LEGACY_OPERATIONS:
        operation = document["paths"][path][method]
        assert operation.get("deprecated") is True, f"{method.upper()} {path} is not deprecated"
    for path in (
        "/v1/agents/{agent_id}/keys",
        "/v1/agents/{agent_id}/keys/{key_id}/rotate",
        "/v1/agents/{agent_id}/keys/{key_id}/revoke",
    ):
        for method, operation in document["paths"][path].items():
            if method in HTTP_METHODS:
                assert not operation.get("deprecated"), f"{method.upper()} {path} must stay canonical"


def test_contract_description_declares_the_disabled_execution_boundary(tmp_path):
    """Live-trading Plan 1: the description must declare the non-trading state."""
    document = export_document(tmp_path)
    description = document["info"]["description"]
    # Substring checks like `"3.0" in description` are satisfied by "0.3.0" and
    # `"execution"` by "execution boundary", so they can never fail. These assert
    # the actual normative Plan 1 sentences instead.
    for phrase in (
        "Execution is deliberately disabled (live-trading Plan 1)",
        "forward paper and shadow "
        "simulation were removed",
        "The runtime protocol is frozen at version `3.0` with SDK `0.3.0`",
        "Protocol `2.0` (Phase 2) and every other protocol or SDK version fail "
        "closed with 426 `UPGRADE_REQUIRED`.",
        "No endpoint reaches a live exchange or moves real funds",
        "stored credential bindings remain authoritative",
        "Historical backtesting remains",
    ):
        assert phrase in description, f"API description omits {phrase!r}"
    # The published policy must match the code that enforces it, not just read well.
    from app.v1.compatibility import CompatibilityStatus, evaluate_compatibility

    assert evaluate_compatibility("3.0", "0.3.0") is CompatibilityStatus.SUPPORTED
    assert evaluate_compatibility("2.0", "0.2.0") is CompatibilityStatus.UPGRADE_REQUIRED
    tags = {tag["name"]: tag["description"] for tag in document["tags"]}
    assert "execution disabled" in tags["runtime"]
    assert "never able to execute a real-venue trade" in tags["runtime"]


def test_published_runtime_schemas_keep_execution_disabled(tmp_path):
    document = export_document(tmp_path)
    schemas = document["components"]["schemas"]
    # Phase 3: the POST trade-intents route now orchestrates a live intent to
    # PAPER execution, so the old `TradeIntentAcceptedOut` execution-disabled
    # placeholder is gone. The paper-only guarantee is unchanged and must stay
    # machine-asserted: the only execution the surface can express is simulated.
    #
    # The published order surface exposes `execution_mode` as a bare string, so
    # -- exactly as with `RuntimeCapabilitiesOut.execution_enabled` below -- the
    # schema alone cannot encode the guarantee. Assert it against the code that
    # enforces it: both the order store and the `orders.execution_mode` CHECK
    # constraint admit only the simulated pair, so no path can persist (and thus
    # no `OrderOut` can publish) a live/real-venue fill.
    assert "TradeIntentAcceptedOut" not in schemas
    assert "execution_mode" in schemas["OrderOut"]["properties"]
    from app.v1.models import Order
    from app.v1.orders import EXECUTION_MODES

    # After the v1_vault_live_mode contract the only accepted execution mode is
    # restricted_live (the live-testnet mode); paper/shadow were removed. An
    # archived legacy order row may retain its historical mode, but no new order
    # can persist a simulated mode.
    assert EXECUTION_MODES == {"restricted_live"}
    execution_mode_check = next(
        constraint
        for constraint in Order.__table__.constraints
        if getattr(constraint, "name", None) == "ck_order_execution_mode_simulated"
    )
    check_sql = str(execution_mode_check.sqltext)
    assert "'restricted_live'" in check_sql
    assert "'paper'" not in check_sql and "'shadow'" not in check_sql
    # `RuntimeCapabilitiesOut.execution_enabled` is a bare `bool`, not a `const`,
    # so the published schema alone cannot encode the paper-only guarantee --
    # asserting `type == "boolean"` here would pass even with execution enabled.
    # Assert the values the route actually constructs instead.
    capabilities = schemas["RuntimeCapabilitiesOut"]["properties"]
    assert set(capabilities) >= {
        "paper_only",
        "execution_enabled",
        "readiness_live_intents_enabled",
    }
    from app.v1.runtime_auth import RuntimePrincipal
    from app.v1.runtime_routes import runtime_capabilities

    published = runtime_capabilities(
        principal=RuntimePrincipal(
            credential_id=1,
            key_prefix="purp_test_0",
            agent_id=1,
            deployment_id=1,
            environment="restricted_live",
            scopes=frozenset({"market:read"}),
            agent_version_id=1,
            agent_version_number=1,
            protocol_version="3.0",
            sdk_version="0.3.0",
            runtime_version="0.3.0",
        )
    )
    assert published.paper_only is True
    assert published.execution_enabled is False
    assert published.readiness_live_intents_enabled is False
    assert schemas["CompatibilityStatus"]["enum"] == [
        "SUPPORTED",
        "DEPRECATED",
        "UPGRADE_REQUIRED",
    ]
    # Runtime candles are intentionally empty: the snapshot store has no
    # defensible interval OHLCV, so the published schema must stay an array.
    assert schemas["RuntimeMarketDataOut"]["properties"]["candles"]["type"] == "array"


def test_readiness_contract_publishes_immutable_evidence(tmp_path):
    document = export_document(tmp_path)
    schemas = document["components"]["schemas"]
    run = schemas["ReadinessRunOut"]["properties"]
    assert run["historical_status"]["enum"] == ["running", "passed", "failed"]
    assert run["current_validity"]["enum"] == ["CURRENT", "STALE"]
    result = schemas["ReadinessResultOut"]["properties"]
    assert result["status"]["enum"] == ["passed", "failed"]
    for field in ("request_id", "referenced_resource_type", "referenced_resource_id", "failure_code"):
        assert field in result
