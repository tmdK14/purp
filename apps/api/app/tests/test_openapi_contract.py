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


def test_openapi_contract_has_v1_enums_tags_decimal_strings_and_idempotency(tmp_path):
    target = tmp_path / "openapi.json"
    export(target)
    document = json.loads(target.read_text(encoding="utf-8"))

    assert document["paths"]["/v1/runtime/capabilities"]["get"]["tags"] == ["runtime"]
    assert document["paths"]["/v1/admin/feature-flags"]["put"]["tags"] == ["admin"]
    assert document["components"]["schemas"]["AgentStatus"]["enum"] == [
        "draft", "testing", "paper", "shadow", "restricted_live", "paused", "failed", "archived"
    ]
    assert document["components"]["schemas"]["VaultOut"]["properties"]["capacity"]["type"] == "string"

    naturally_repeatable = {("post", "/v1/runtime/heartbeat")}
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


RUNTIME_PATHS = {
    "/v1/runtime/capabilities",
    "/v1/runtime/context",
    "/v1/runtime/heartbeat",
    "/v1/runtime/market-data",
    "/v1/runtime/positions",
    "/v1/runtime/risk-limits",
    "/v1/runtime/decisions",
    "/v1/runtime/logs",
    "/v1/runtime/trade-intents",
    "/v1/runtime/readiness-runs",
    "/v1/runtime/readiness-runs/{run_id}/finalize",
}

MANAGEMENT_PATHS = {
    "/v1/agents",
    "/v1/agents/{agent_id}",
    "/v1/agents/{agent_id}/versions",
    "/v1/agents/{agent_id}/versions/{version_id}/activate",
    "/v1/agents/{agent_id}/deployments",
    "/v1/agents/{agent_id}/pause",
    "/v1/agents/{agent_id}/resume",
    "/v1/agents/{agent_id}/keys",
    "/v1/agents/{agent_id}/keys/{key_id}/rotate",
    "/v1/agents/{agent_id}/keys/{key_id}/revoke",
    "/v1/agents/{agent_id}/readiness-runs",
    "/v1/agents/{agent_id}/readiness-runs/{run_id}",
    "/v1/agents/{agent_id}/stream-ticket",
    "/v1/agents/{agent_id}/events",
}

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
    for path in RUNTIME_PATHS | MANAGEMENT_PATHS:
        assert path in paths, f"{path} is absent from the published contract"
    assert set(document["components"]["schemas"]["ErrorEnvelope"]["required"]) == {
        "code",
        "message",
        "request_id",
        "details",
    }


def test_error_envelope_publishes_every_stable_error_code(tmp_path):
    from app.v1.errors import ErrorCode

    document = export_document(tmp_path)
    schemas = document["components"]["schemas"]
    assert schemas["ErrorCode"]["enum"] == [code.value for code in ErrorCode]
    envelope = schemas["ErrorEnvelope"]
    assert envelope["properties"]["code"]["$ref"] == "#/components/schemas/ErrorCode"
    assert envelope["properties"]["details"]["type"] == "object"
    assert envelope["properties"]["request_id"]["type"] == "string"


def test_every_versioned_operation_documents_the_error_envelope(tmp_path):
    document = export_document(tmp_path)
    reference = {"$ref": "#/components/schemas/ErrorEnvelope"}
    for path, method, operation in operations(document):
        if not path.startswith("/v1/"):
            continue
        default = operation["responses"].get("default")
        assert default is not None, f"{method.upper()} {path} lacks an error envelope"
        assert default["content"]["application/json"]["schema"] == reference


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


def test_contract_description_declares_the_paper_only_runtime_boundary(tmp_path):
    document = export_document(tmp_path)
    description = document["info"]["description"]
    for phrase in ("paper-only", "2.0", "0.2.0", "execution"):
        assert phrase in description, f"API description omits {phrase!r}"
    tags = {tag["name"]: tag["description"] for tag in document["tags"]}
    assert "paper-only" in tags["runtime"]


def test_published_runtime_schemas_keep_execution_disabled(tmp_path):
    document = export_document(tmp_path)
    schemas = document["components"]["schemas"]
    assert schemas["TradeIntentAcceptedOut"]["properties"]["execution_enabled"]["const"] is False
    assert schemas["TradeIntentAcceptedOut"]["properties"]["status"]["const"] == "received"
    capabilities = schemas["RuntimeCapabilitiesOut"]["properties"]
    assert capabilities["paper_only"]["type"] == "boolean"
    assert capabilities["execution_enabled"]["type"] == "boolean"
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
