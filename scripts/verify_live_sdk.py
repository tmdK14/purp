"""Run the packed TypeScript SDK against a real loopback FastAPI process.

The runtime credential exists only in this Python process and the environment
of the short-lived Node probe. It is never written, printed, or placed on a
command line. The temporary SQLite database and external npm consumer are
removed at the end of the run.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import quote

import httpx


ROOT = Path(__file__).resolve().parents[1]
API_ROOT = ROOT / "apps" / "api"
sys.path.insert(0, str(API_ROOT))
NODE_PROBE = r'''import assert from "node:assert/strict";
import { PurpAgent, PurpError } from "@purp/sdk";
import { startReadinessSession } from "@purp/sdk/readiness";

const baseUrl = process.env.PURP_BASE_URL;
const apiKey = process.env.PURP_AGENT_API_KEY;
assert(baseUrl && apiKey, "live SDK probe environment is incomplete");

const requestObservations = [];
const observedFetch = async (input, init = {}) => {
  const inputRequest = input instanceof Request ? input : null;
  const headers = new Headers(inputRequest?.headers);
  new Headers(init.headers).forEach((value, name) => headers.set(name, value));
  const rawUrl = inputRequest?.url ?? String(input);
  requestObservations.push({
    method: String(init.method ?? inputRequest?.method ?? "GET").toUpperCase(),
    path: new URL(rawUrl).pathname,
    readinessRun: headers.get("X-Purp-Readiness-Run"),
  });
  return globalThis.fetch(input, init);
};

const agent = new PurpAgent({
  baseUrl,
  apiKey,
  protocolVersion: "2.0",
  runtimeVersion: "phase2-live-proof/0.2.0",
  agentVersion: 1,
  contextCacheMs: 0,
}, { fetch: observedFetch });
const connected = await agent.connect({ retries: 0 });
assert.equal(connected.compatibility, "SUPPORTED");
assert.equal(connected.serverCompatibility, "SUPPORTED");
assert.equal(connected.deploymentMode, "paper");
assert.equal(connected.executionEnabled, false);

const readiness = await startReadinessSession(agent, {
  idempotencyKey: "live-sdk-readiness-start",
});
await agent.getContext({ forceRefresh: true, retries: 0 });

const idempotencyKey = "live-sdk-decision-conflict";
await agent.writeDecision(
  { decision_type: "readiness", summary: "packed SDK live proof" },
  { idempotencyKey },
);
let conflict;
try {
  await agent.writeDecision(
    { decision_type: "readiness", summary: "changed payload" },
    { idempotencyKey },
  );
} catch (error) {
  conflict = error;
}
assert(conflict instanceof PurpError);
assert.equal(conflict.code, "IDEMPOTENCY_CONFLICT");
await readiness.finalize({ idempotencyKey: "live-sdk-readiness-finalize" });

process.stdout.write(JSON.stringify({
  compatibility: connected.serverCompatibility,
  conflict: conflict.code,
  readinessRunId: readiness.runId,
  requestObservations,
}));
'''

READINESS_HEADER = "X-Purp-Readiness-Run"
PACKED_CLI_PACKAGE = "@purp/cli"
REQUIRED_ATTESTATIONS = {
    "authentication",
    "heartbeat",
    "context",
    "market_data",
    "risk_limits",
    "decision_write",
    "log_write",
    "intent_schema",
    "invalid_market",
    "duplicate_idempotency",
}
# Kept only for the legacy SDK probe validator's positive-control unit tests.
# The release path below runs packed `purp test` and requires all ten names.
LEGACY_SDK_ATTESTATIONS = {"authentication", "context", "decision_write"}


def _run(
    command: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
    capture: bool = False,
    timeout: float | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        cwd=cwd,
        env=env,
        check=check,
        text=True,
        capture_output=capture,
        timeout=timeout,
    )


def _credential_representations(credential: str) -> frozenset[str]:
    raw = credential.encode("utf-8")
    digest = hashlib.sha256(raw).digest()
    standard = base64.b64encode(raw).decode("ascii")
    urlsafe = base64.urlsafe_b64encode(raw).decode("ascii")
    digest_standard = base64.b64encode(digest).decode("ascii")
    digest_urlsafe = base64.urlsafe_b64encode(digest).decode("ascii")
    return frozenset(
        {
            credential,
            quote(credential, safe="~()*!.'-_"),
            quote(credential, safe=";/?:@&=+$,-_.!~*'()#"),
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
    )


def _parse_probe_result(
    result: subprocess.CompletedProcess[str], credential: str
) -> dict[str, Any]:
    streams = f"{result.stdout or ''}\n{result.stderr or ''}"
    if any(
        value and value in streams
        for value in _credential_representations(credential)
    ):
        raise RuntimeError("Node probe emitted protected credential material")
    if result.returncode != 0:
        raise RuntimeError(f"Node probe failed with exit status {result.returncode}")
    try:
        evidence = json.loads(result.stdout)
    except (TypeError, json.JSONDecodeError):
        raise RuntimeError("Node probe returned invalid evidence") from None
    if not isinstance(evidence, dict):
        raise RuntimeError("Node probe returned invalid evidence")
    return evidence


def _validate_agent_kit_revision(agent_kit: Path, expected: str | None) -> None:
    # Both the revision match and the cleanliness check below are mandatory: a
    # run that omits the pin cannot establish which SDK it packed, so there is
    # no legitimate path that skips them.
    if expected is None:
        raise RuntimeError("An expected agent-kit revision is required")
    if len(expected) != 40 or any(
        character not in "0123456789abcdef" for character in expected
    ):
        raise RuntimeError("Expected agent-kit revision must be a full lowercase SHA-1")
    result = _run(["git", "rev-parse", "HEAD"], cwd=agent_kit, capture=True)
    if result.stdout.strip() != expected:
        raise RuntimeError("Agent-kit checkout does not match the pinned revision")
    # This gate packs the WORKING TREE, not the commit. Without this check it
    # reports "matches the pinned revision" while testing arbitrary uncommitted
    # code, so the evidence would not establish that the SDK tested is the SDK
    # pinned. Untracked files are included: they can be packed too.
    status = _run(
        ["git", "status", "--porcelain", "--untracked-files=normal"],
        cwd=agent_kit,
        capture=True,
    )
    dirty = [line for line in status.stdout.splitlines() if line.strip()]
    if dirty:
        listed = "\n  ".join(dirty[:20])
        raise RuntimeError(
            "Agent-kit worktree is dirty; the packed artifacts would not match "
            f"the pinned revision {expected}:\n  {listed}"
        )


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def _validate_probe_evidence(
    evidence: dict[str, Any],
    run: Any,
    observed: list[Any],
    decision: Any,
) -> dict[str, Any]:
    _require(
        evidence.get("compatibility") == "SUPPORTED",
        "packed SDK compatibility evidence is invalid",
    )
    _require(
        evidence.get("conflict") == "IDEMPOTENCY_CONFLICT",
        "packed SDK idempotency evidence is invalid",
    )
    _require(run is not None, "packed SDK readiness run is missing")
    _require(
        evidence.get("readinessRunId") == run.id,
        "packed SDK readiness run identifier is invalid",
    )
    _require(
        run.completed_at is not None and run.status == "failed",
        "partial packed SDK readiness run was not finalized",
    )

    by_name = {result.test_name: result for result in observed}
    _require(
        len(observed) == len(LEGACY_SDK_ATTESTATIONS)
        and set(by_name) == LEGACY_SDK_ATTESTATIONS,
        "packed SDK attestation names are invalid",
    )
    for result in by_name.values():
        _require(
            result.readiness_run_id == run.id,
            "packed SDK attestation run identifier is invalid",
        )
        _require(result.status == "passed", "packed SDK attestation status is invalid")
        _require(
            result.completed_at is not None,
            "packed SDK attestation completion evidence is missing",
        )
        _require(bool(result.request_id), "packed SDK attestation request evidence is missing")
        _require(result.failure_code == "", "packed SDK attestation failure is invalid")
        _require(
            result.deployment_id == run.deployment_id
            and result.agent_version_id == run.agent_version_id
            and result.credential_id == run.credential_id,
            "packed SDK attestation authority evidence is invalid",
        )
        _require(
            result.protocol_version == run.protocol_version
            and result.sdk_version == run.sdk_version
            and result.runtime_version == run.runtime_version,
            "packed SDK attestation version evidence is invalid",
        )

    authentication = by_name["authentication"]
    _require(
        authentication.referenced_resource_type == "credential"
        and authentication.referenced_resource_id == str(run.credential_id),
        "packed SDK authentication resource evidence is invalid",
    )
    context = by_name["context"]
    _require(
        context.referenced_resource_type == "deployment"
        and context.referenced_resource_id == str(run.deployment_id),
        "packed SDK context resource evidence is invalid",
    )
    decision_result = by_name["decision_write"]
    _require(
        decision_result.referenced_resource_type == "decision" and decision is not None,
        "packed SDK decision resource evidence is invalid",
    )
    _require(
        decision_result.referenced_resource_id == str(decision.id)
        and decision.agent_id == run.agent_id
        and decision.deployment_id == run.deployment_id
        and decision.agent_version_id == run.agent_version_id,
        "packed SDK decision authority evidence is invalid",
    )

    requests = evidence.get("requestObservations")
    _require(isinstance(requests, list), "packed SDK request observations are missing")
    run_header = str(run.id)

    def matching(method: str, path: str) -> list[dict[str, Any]]:
        return [
            item
            for item in requests
            if isinstance(item, dict)
            and item.get("method") == method
            and item.get("path") == path
        ]

    starts = matching("POST", "/v1/runtime/readiness-runs")
    _require(
        len(starts) == 1 and starts[0].get("readinessRun") is None,
        "packed SDK readiness start header evidence is invalid",
    )
    contexts = matching("GET", "/v1/runtime/context")
    _require(
        len(contexts) == 2
        and {item.get("readinessRun") for item in contexts} == {None, run_header},
        "packed SDK context header evidence is invalid",
    )
    decisions = matching("POST", "/v1/runtime/decisions")
    _require(
        len(decisions) == 2
        and all(item.get("readinessRun") == run_header for item in decisions),
        "packed SDK decision header evidence is invalid",
    )
    finalizes = matching(
        "POST", f"/v1/runtime/readiness-runs/{run.id}/finalize"
    )
    _require(
        len(finalizes) == 1 and finalizes[0].get("readinessRun") == run_header,
        "packed SDK finalize header evidence is invalid",
    )

    validated = dict(evidence)
    validated["attestedTests"] = sorted(by_name)
    validated["readinessStatus"] = run.status
    validated["readinessHeader"] = READINESS_HEADER
    return validated


def _npm() -> str:
    executable = shutil.which("npm.cmd") or shutil.which("npm")
    if executable is None:
        raise RuntimeError("npm is required for the packed SDK live proof")
    return executable


def _pack(package: Path, destination: Path) -> Path:
    result = _run(
        [_npm(), "pack", "--json", "--pack-destination", str(destination)],
        cwd=package,
        capture=True,
    )
    payload = json.loads(result.stdout)
    if not isinstance(payload, list) or len(payload) != 1:
        raise RuntimeError("npm pack returned an unexpected manifest")
    tarball = destination / payload[0]["filename"]
    if not tarball.is_file():
        raise RuntimeError(f"npm pack did not create {tarball.name}")
    return tarball


def _external_consumer(agent_kit: Path, temp: Path) -> Path:
    _run([_npm(), "run", "build"], cwd=agent_kit)
    tarballs = temp / "tarballs"
    tarballs.mkdir()
    protocol = _pack(agent_kit / "packages" / "protocol", tarballs)
    sdk = _pack(agent_kit / "packages" / "sdk-typescript", tarballs)
    cli = _pack(agent_kit / "packages" / "cli", tarballs)
    consumer = temp / "consumer"
    consumer.mkdir()
    (consumer / "package.json").write_text(
        json.dumps(
            {
                "name": "purp-live-sdk-proof",
                "version": "1.0.0",
                "private": True,
                "type": "module",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    npm_env = os.environ.copy()
    npm_env.update(
        {
            "npm_config_audit": "false",
            "npm_config_fund": "false",
            "npm_config_update_notifier": "false",
        }
    )
    # Install the exact packed tarballs from the isolated consumer using normal
    # registry access. `--offline` is deliberately NOT used: a clean GitHub
    # runner has no populated npm cache, so an offline install of the packed
    # consumer fails with ENOTCACHED on the first uncached transitive dependency
    # (e.g. the CLI's `commander`). `--ignore-scripts` blocks tarball lifecycle
    # scripts; `--no-audit`/`--no-fund` keep the install quiet and deterministic.
    # The tarballs' existence is already asserted by `_pack` before this runs.
    _run(
        [
            _npm(),
            "install",
            "--no-save",
            "--package-lock=false",
            "--ignore-scripts",
            "--no-audit",
            "--no-fund",
            str(protocol),
            str(sdk),
            str(cli),
        ],
        cwd=consumer,
        env=npm_env,
    )
    (consumer / "probe.mjs").write_text(NODE_PROBE, encoding="utf-8")
    return consumer


def _configure_database(temp: Path) -> dict[str, str]:
    database = (temp / "live-sdk.db").as_posix()
    env = os.environ.copy()
    env.update(
        {
            "PURP_DATABASE_URL": f"sqlite:///{database}",
            "PURP_AGENT_KEY_PEPPER": "live-sdk-proof-test-pepper",
            "PURP_AGENT_KEY_PEPPER_VERSION": "77",
            "PURP_AGENT_KEY_PREVIOUS_PEPPERS_JSON": "{}",
            "PURP_RUNTIME_PROTOCOL_SUPPORTED": "3.0",
            "PURP_RUNTIME_SDK_SUPPORTED": "0.3.0",
            "PURP_RUNTIME_REDIS_URL": "",
            "PURP_RUNTIME_REQUIRE_REDIS": "false",
            "PURP_RETENTION_INTERVAL_SECONDS": "0",
            "PURP_AUTO_COLLECT": "false",
            "PURP_WALLET_AUTO_COLLECT": "false",
            "PURP_WALLET_DISCOVERY_ENABLED": "false",
            "PURP_WALLET_EVENT_STREAM": "false",
            "PURP_EXECUTION_ENABLED": "false",
            "PURP_LAUNCHPAD_ENABLED": "false",
            "PURP_AGENT_WORKER_ENABLED": "false",
            "PURP_RUNTIME_MONITOR_SECONDS": "0",
            "PURP_AGENT_SOURCE_REFRESH_ENABLED": "false",
            "PURP_AGENT_LIVE_TRADING_ENABLED": "false",
        }
    )
    os.environ.update({key: value for key, value in env.items() if key.startswith("PURP_")})
    _run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=API_ROOT, env=env)
    return env


def _seed_runtime() -> tuple[str, object]:
    from sqlmodel import Session

    from app.config import settings
    from app.database import engine
    from app.models import AgentDeployment, Market, MarketSnapshot, StrategyAgent, Venue
    from app.v1.credentials import CANONICAL_RUNTIME_SCOPES, generate_agent_key
    from app.v1.models import AgentApiKey, AgentVersion, User, Vault, VaultRiskLimits

    now = datetime.now(timezone.utc)
    owner = "0x" + "7" * 40
    with Session(engine) as session:
        user = User(wallet_address=owner)
        session.add(user)
        session.flush()
        agent = StrategyAgent(
            owner_address=owner,
            owner_wallet_address=owner,
            owner_user_id=user.id,
            name="Packed SDK Live Proof",
            slug="packed-sdk-live-proof",
            status="paper",
        )
        session.add(agent)
        session.flush()
        version = AgentVersion(
            agent_id=agent.id,
            version_number=1,
            runtime_protocol_version="3.0",
            activated_at=now,
        )
        vault = Vault(
            agent_id=agent.id,
            name="Packed SDK Proof Vault",
            mode="restricted_live",
            status="active",
            capacity=Decimal("10000"),
            net_asset_value=Decimal("10000"),
        )
        session.add_all([version, vault])
        session.flush()
        agent.current_version_id = version.id
        agent.vault_id = vault.id
        limits = VaultRiskLimits(
            vault_id=vault.id,
            max_leverage=Decimal("2"),
            max_order_notional=Decimal("100"),
            allowed_markets=["BTC-PERP"],
            allowed_order_types=["market", "limit"],
        )
        deployment = AgentDeployment(
            agent_id=agent.id,
            agent_version_id=version.id,
            spec_hash="packed-sdk-live-proof",
            owner_address=owner,
            idempotency_key="packed-sdk-live-proof",
            mode="restricted_live",
            environment="restricted_live",
            status="running",
        )
        session.add_all([agent, limits, deployment])
        session.flush()
        venue = Venue(name="Packed gate", slug="packed-gate", type="DEX")
        session.add(venue)
        session.flush()
        market = Market(
            venue_id=venue.id,
            symbol="BTC-PERP",
            base_asset="BTC",
            quote_asset="USDC",
            market_type="perp",
        )
        session.add(market)
        session.flush()
        session.add(
            MarketSnapshot(
                market_id=market.id,
                timestamp=now,
                mark_price=60_000,
                volume_24h=1_000_000,
            )
        )
        generated = generate_agent_key("paper", settings.pepper_registry)
        credential = AgentApiKey(
            agent_id=agent.id,
            deployment_id=deployment.id,
            key_prefix=generated.prefix,
            key_hash=generated.digest,
            scopes=sorted(CANONICAL_RUNTIME_SCOPES),
            environment="restricted_live",
            digest_algorithm=generated.digest_algorithm,
            pepper_version=generated.pepper_version,
            credential_schema_version=generated.credential_schema_version,
            legacy_scope_version=1,
        )
        session.add(credential)
        session.commit()
    return generated.plaintext, engine


def _validate_cli_evidence(
    result: subprocess.CompletedProcess[str], credential: str, run: Any, observed: list[Any]
) -> dict[str, Any]:
    streams = f"{result.stdout or ''}\n{result.stderr or ''}"
    if any(value and value in streams for value in _credential_representations(credential)):
        raise RuntimeError("Packed CLI emitted protected credential material")
    _require(result.returncode == 0, "packed purp test returned nonzero")
    _require(run is not None, "packed CLI readiness run is missing")
    _require(run.status == "passed" and run.completed_at is not None, "packed CLI readiness did not pass")
    by_name = {item.test_name: item for item in observed}
    _require(set(by_name) == REQUIRED_ATTESTATIONS, "packed CLI attestation names are invalid")
    _require(len(observed) == 10, "packed CLI must persist exactly ten readiness results")
    for name, item in by_name.items():
        _require(item.status == "passed", f"packed CLI attestation failed: {name}")
        _require(bool(item.request_id), f"packed CLI request evidence is missing: {name}")
        _require(item.completed_at is not None, f"packed CLI completion evidence is missing: {name}")
        _require(
            item.deployment_id == run.deployment_id
            and item.agent_version_id == run.agent_version_id
            and item.credential_id == run.credential_id,
            f"packed CLI authority evidence is invalid: {name}",
        )
    _require(by_name["invalid_market"].failure_code == "UNSUPPORTED_MARKET", "invalid-market proof is missing")
    _require(by_name["duplicate_idempotency"].failure_code == "IDEMPOTENCY_REPLAY", "same-key replay proof is missing")
    _require("paper intent" in streams and "same-key replay verified" in streams, "structural intent disclosure is missing")
    return {
        "attestedTests": sorted(by_name),
        "readinessStatus": run.status,
        "readinessHeader": READINESS_HEADER,
    }


def _serve_and_probe(consumer: Path, credential: str, engine: object) -> dict[str, object]:
    import uvicorn
    from sqlmodel import Session, select

    from app.main import app
    from app.v1.models import ReadinessResult, ReadinessRun, V1AgentDecision

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(128)
    port = listener.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(app, log_level="critical", access_log=False, lifespan="on")
    )
    worker = threading.Thread(
        target=server.run,
        kwargs={"sockets": [listener]},
        name="purp-live-sdk-uvicorn",
        daemon=True,
    )
    worker.start()
    deadline = time.monotonic() + 20
    while not server.started and worker.is_alive() and time.monotonic() < deadline:
        time.sleep(0.05)
    if not server.started:
        server.should_exit = True
        worker.join(timeout=5)
        listener.close()
        if worker.is_alive():
            raise RuntimeError("loopback FastAPI server did not stop after startup failed")
        raise RuntimeError("loopback FastAPI server did not start")

    try:
        node = shutil.which("node")
        if node is None:
            raise RuntimeError("Node.js is required for the packed SDK live proof")
        child_env = os.environ.copy()
        child_env.update(
            {
                "PURP_BASE_URL": f"http://127.0.0.1:{port}",
                "PURP_AGENT_API_KEY": credential,
            }
        )
        base_url = f"http://127.0.0.1:{port}"
        common_headers = {
            "Authorization": f"Bearer {credential}",
            "X-Purp-Protocol-Version": "3.0",
            "X-Purp-SDK-Version": "0.3.0",
        }
        missing_runtime = httpx.get(
            f"{base_url}/v1/runtime/capabilities",
            headers=common_headers | {"X-Purp-Agent-Version": "1"},
            timeout=10,
        )
        _require(
            missing_runtime.status_code == 426
            and missing_runtime.json().get("code") == "UPGRADE_REQUIRED",
            "missing X-Purp-Runtime-Version was not rejected",
        )
        invalid_agent = httpx.get(
            f"{base_url}/v1/runtime/capabilities",
            headers=common_headers
            | {
                "X-Purp-Runtime-Version": "strict-auth-probe/0.3.0",
                "X-Purp-Agent-Version": "invalid agent version",
            },
            timeout=10,
        )
        _require(
            invalid_agent.status_code == 409
            and invalid_agent.json().get("code") == "AGENT_VERSION_MISMATCH",
            "invalid agent version was not rejected",
        )
        result = _run(
            [
                node,
                str(consumer / "node_modules" / "@purp" / "cli" / "dist" / "cli.js"),
                "test",
                "--api-base-url",
                base_url,
                "--agent-version",
                "1",
                "--config-dir",
                str(consumer / "cli-config"),
            ],
            cwd=consumer,
            env=child_env,
            capture=True,
            timeout=30,
            check=False,
        )
        with Session(engine) as session:
            run = session.exec(select(ReadinessRun).order_by(ReadinessRun.id.desc())).first()
            observed = (
                session.exec(
                    select(ReadinessResult).where(ReadinessResult.readiness_run_id == run.id)
                ).all()
                if run is not None
                else []
            )
        return _validate_cli_evidence(result, credential, run, observed)
    finally:
        server.should_exit = True
        worker.join(timeout=10)
        listener.close()
        if worker.is_alive():
            raise RuntimeError("loopback FastAPI server did not stop")


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--agent-kit", required=True, type=Path)
    # Mandatory: the gate packs the working tree, so without a pinned revision
    # it cannot prove the SDK it tested is the SDK under review.
    parser.add_argument("--expected-agent-kit-revision", required=True)
    return parser


def main() -> int:
    parser = _build_arg_parser()
    args = parser.parse_args()
    agent_kit = args.agent_kit.resolve()
    if not (agent_kit / "packages" / "sdk-typescript" / "package.json").is_file():
        raise SystemExit("--agent-kit must point at the purp-agent-kit repository")
    _validate_agent_kit_revision(agent_kit, args.expected_agent_kit_revision)

    with TemporaryDirectory(prefix="purp-live-sdk-") as directory:
        temp = Path(directory)
        consumer = _external_consumer(agent_kit, temp)
        _configure_database(temp)
        credential, engine = _seed_runtime()
        try:
            evidence = _serve_and_probe(consumer, credential, engine)
        finally:
            engine.dispose()

    print(
        f"live packed {PACKED_CLI_PACKAGE} proof: "
        f"readiness_header={evidence['readinessHeader']} "
        f"attested={','.join(evidence['attestedTests'])} "
        f"readiness_status={evidence['readinessStatus']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
