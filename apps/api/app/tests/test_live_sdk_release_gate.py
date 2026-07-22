from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest


ROOT = Path(__file__).resolve().parents[4]
SCRIPT = ROOT / "scripts" / "verify_live_sdk.py"
SPEC = importlib.util.spec_from_file_location("verify_live_sdk", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
live_sdk = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(live_sdk)

CANARY = "purp_test_stream-canary.+/=?_FormalFix"


def _representations(secret: str) -> set[str]:
    raw = secret.encode("utf-8")
    digest = hashlib.sha256(raw).digest()
    standard = base64.b64encode(raw).decode("ascii")
    urlsafe = base64.urlsafe_b64encode(raw).decode("ascii")
    digest_standard = base64.b64encode(digest).decode("ascii")
    digest_urlsafe = base64.urlsafe_b64encode(digest).decode("ascii")
    return {
        secret,
        quote(secret, safe="~()*!.'-_"),
        quote(secret, safe=";/?:@&=+$,-_.!~*'()#"),
        standard,
        standard.rstrip("="),
        urlsafe,
        urlsafe.rstrip("="),
        raw.hex(),
        raw.hex().upper(),
        digest.hex(),
        digest.hex().upper(),
        digest_standard,
        digest_standard.rstrip("="),
        digest_urlsafe,
        digest_urlsafe.rstrip("="),
    }


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_probe_parser_rejects_every_supported_secret_representation(stream: str):
    clean = json.dumps({"readinessRunId": 1})
    for representation in _representations(CANARY):
        result = subprocess.CompletedProcess(
            ["node", "probe.mjs"],
            0,
            stdout=f"{representation}\n{clean}" if stream == "stdout" else clean,
            stderr=representation if stream == "stderr" else "",
        )
        with pytest.raises(RuntimeError, match="protected credential material") as caught:
            live_sdk._parse_probe_result(result, CANARY)
        assert CANARY not in str(caught.value)
        assert representation not in str(caught.value)


def test_real_child_stream_leak_fails_before_probe_json_is_parsed():
    env = os.environ.copy()
    env["FORMAL_FIX_CANARY"] = CANARY
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import json, os, sys; "
                "sys.stderr.write(os.environ['FORMAL_FIX_CANARY']); "
                "sys.stdout.write(json.dumps({'readinessRunId': 1}))"
            ),
        ],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )

    with pytest.raises(RuntimeError, match="protected credential material"):
        live_sdk._parse_probe_result(result, CANARY)


def _valid_evidence_fixture():
    run = SimpleNamespace(
        id=301,
        agent_id=7,
        deployment_id=71,
        agent_version_id=70,
        credential_id=91,
        protocol_version="2.0",
        sdk_version="0.2.0",
        runtime_version="phase2-live-proof/0.2.0",
        status="failed",
        completed_at=object(),
    )

    def result(name: str, resource_type: str, resource_id: str):
        return SimpleNamespace(
            readiness_run_id=run.id,
            test_name=name,
            status="passed",
            deployment_id=run.deployment_id,
            agent_version_id=run.agent_version_id,
            credential_id=run.credential_id,
            protocol_version=run.protocol_version,
            sdk_version=run.sdk_version,
            runtime_version=run.runtime_version,
            request_id=f"req-{name}",
            referenced_resource_type=resource_type,
            referenced_resource_id=resource_id,
            failure_code="",
            completed_at=object(),
        )

    observed = [
        result("authentication", "credential", str(run.credential_id)),
        result("context", "deployment", str(run.deployment_id)),
        result("decision_write", "decision", "501"),
    ]
    decision = SimpleNamespace(
        id=501,
        agent_id=run.agent_id,
        deployment_id=run.deployment_id,
        agent_version_id=run.agent_version_id,
    )
    evidence = {
        "compatibility": "SUPPORTED",
        "conflict": "IDEMPOTENCY_CONFLICT",
        "readinessRunId": run.id,
        "requestObservations": [
            {"method": "GET", "path": "/v1/runtime/context", "readinessRun": None},
            {"method": "POST", "path": "/v1/runtime/readiness-runs", "readinessRun": None},
            {"method": "GET", "path": "/v1/runtime/context", "readinessRun": str(run.id)},
            {"method": "POST", "path": "/v1/runtime/decisions", "readinessRun": str(run.id)},
            {"method": "POST", "path": "/v1/runtime/decisions", "readinessRun": str(run.id)},
            {
                "method": "POST",
                "path": f"/v1/runtime/readiness-runs/{run.id}/finalize",
                "readinessRun": str(run.id),
            },
        ],
    }
    return evidence, run, observed, decision


def test_attestation_validator_accepts_status_resources_and_readiness_headers():
    evidence, run, observed, decision = _valid_evidence_fixture()

    result = live_sdk._validate_probe_evidence(evidence, run, observed, decision)

    assert result["attestedTests"] == ["authentication", "context", "decision_write"]
    assert result["readinessStatus"] == "failed"
    assert result["readinessHeader"] == "X-Purp-Readiness-Run"


@pytest.mark.parametrize("mutation", ["status", "resource", "request_id", "header"])
def test_attestation_validator_rejects_wrong_status_resource_or_header(mutation: str):
    evidence, run, observed, decision = _valid_evidence_fixture()
    evidence = deepcopy(evidence)
    observed = deepcopy(observed)
    if mutation == "status":
        observed[1].status = "failed"
    elif mutation == "resource":
        observed[2].referenced_resource_id = "999"
    elif mutation == "request_id":
        observed[0].request_id = ""
    else:
        evidence["requestObservations"][2]["readinessRun"] = None

    with pytest.raises(AssertionError):
        live_sdk._validate_probe_evidence(evidence, run, observed, decision)
