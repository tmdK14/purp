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
