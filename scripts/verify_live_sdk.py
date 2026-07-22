"""Run the packed TypeScript SDK against a real loopback FastAPI process.

The runtime credential exists only in this Python process and the environment
of the short-lived Node probe. It is never written, printed, or placed on a
command line. The temporary SQLite database and external npm consumer are
removed at the end of the run.
"""
from __future__ import annotations

import argparse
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


ROOT = Path(__file__).resolve().parents[1]
API_ROOT = ROOT / "apps" / "api"
sys.path.insert(0, str(API_ROOT))
NODE_PROBE = r'''import assert from "node:assert/strict";
import { PurpAgent, PurpError } from "@purp/sdk";
import { startReadinessSession } from "@purp/sdk/readiness";

const baseUrl = process.env.PURP_BASE_URL;
const apiKey = process.env.PURP_AGENT_API_KEY;
assert(baseUrl && apiKey, "live SDK probe environment is incomplete");

const agent = new PurpAgent({
  baseUrl,
  apiKey,
  protocolVersion: "2.0",
  runtimeVersion: "phase2-live-proof/0.2.0",
  agentVersion: 1,
  contextCacheMs: 0,
});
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
  readinessHeader: "X-Purp-Readiness-Run",
}));
'''


def _run(
    command: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
    capture: bool = False,
    timeout: float | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        cwd=cwd,
        env=env,
        check=True,
        text=True,
        capture_output=capture,
        timeout=timeout,
    )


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
    _run(
        [
            _npm(),
            "install",
            "--no-save",
            "--package-lock=false",
            "--offline",
            str(protocol),
            str(sdk),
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
            "PURP_RUNTIME_PROTOCOL_SUPPORTED": "2.0",
            "PURP_RUNTIME_SDK_SUPPORTED": "0.2.0",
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
    from app.models import AgentDeployment, StrategyAgent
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
            runtime_protocol_version="2.0",
            activated_at=now,
        )
        vault = Vault(
            agent_id=agent.id,
            name="Packed SDK Proof Vault",
            mode="paper",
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
            mode="paper",
            environment="paper",
            status="running",
        )
        session.add_all([agent, limits, deployment])
        session.flush()
        generated = generate_agent_key("paper", settings.pepper_registry)
        credential = AgentApiKey(
            agent_id=agent.id,
            deployment_id=deployment.id,
            key_prefix=generated.prefix,
            key_hash=generated.digest,
            scopes=sorted(CANONICAL_RUNTIME_SCOPES),
            environment="paper",
            digest_algorithm=generated.digest_algorithm,
            pepper_version=generated.pepper_version,
            credential_schema_version=generated.credential_schema_version,
            legacy_scope_version=1,
        )
        session.add(credential)
        session.commit()
    return generated.plaintext, engine


def _serve_and_probe(consumer: Path, credential: str, engine: object) -> dict[str, object]:
    import uvicorn
    from sqlmodel import Session, select

    from app.main import app
    from app.v1.models import ReadinessResult, ReadinessRun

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
        result = _run(
            [node, "probe.mjs"],
            cwd=consumer,
            env=child_env,
            capture=True,
            timeout=30,
        )
        evidence = json.loads(result.stdout)
        with Session(engine) as session:
            observed = session.exec(
                select(ReadinessResult).where(
                    ReadinessResult.readiness_run_id == evidence["readinessRunId"]
                )
            ).all()
            run = session.get(ReadinessRun, evidence["readinessRunId"])
        names = sorted(result.test_name for result in observed)
        required_attestations = {"authentication", "context", "decision_write"}
        if not required_attestations.issubset(names):
            raise AssertionError(
                "packed SDK did not bind X-Purp-Readiness-Run to runtime calls"
            )
        if run is None or run.completed_at is None or run.status != "failed":
            raise AssertionError(
                "partial packed-SDK readiness probe was not finalized as failed"
            )
        evidence["attestedTests"] = names
        evidence["readinessStatus"] = run.status
        return evidence
    finally:
        server.should_exit = True
        worker.join(timeout=10)
        listener.close()
        if worker.is_alive():
            raise RuntimeError("loopback FastAPI server did not stop")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--agent-kit", required=True, type=Path)
    args = parser.parse_args()
    agent_kit = args.agent_kit.resolve()
    if not (agent_kit / "packages" / "sdk-typescript" / "package.json").is_file():
        raise SystemExit("--agent-kit must point at the purp-agent-kit repository")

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
        "live SDK proof: "
        f"compatibility={evidence['compatibility']} "
        f"readiness_header={evidence['readinessHeader']} "
        f"attested={','.join(evidence['attestedTests'])} "
        f"readiness_status={evidence['readinessStatus']} "
        f"conflict={evidence['conflict']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
