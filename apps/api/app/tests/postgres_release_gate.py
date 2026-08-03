"""PostgreSQL-only release races, invoked explicitly by CI.

This module deliberately fails at import time when the service DSN is absent.
It is not part of default local collection because a SQLite pass cannot prove
PostgreSQL locking or unique-conflict behavior.
"""
from __future__ import annotations

import hashlib
import os
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import text
from sqlmodel import Session, create_engine, select

from app.database import repository_alembic_head, repository_alembic_heads
from app.models import AgentDeployment, AuditEvent, StrategyAgent
from app.services.auth import Principal
from app.v1.credentials import PepperRegistry, issue_credential, rotate_credential
from app.v1.errors import V1Error
from app.v1.heartbeat import accept_heartbeat, claim_heartbeat_watermark, database_now
from app.v1.idempotency import claim_idempotency, complete_idempotency
from app.v1.models import (
    AgentApiKey,
    AgentVersion,
    IdempotencyRecord,
    ReadinessRun,
    RuntimeEvent,
    User,
)
from app.v1.readiness import finalize_readiness_run
from app.v1.runtime_auth import RuntimePrincipal
from app.v1.lifecycle import create_deployment, transition_owner_deployment
from app.v1.schemas import DraftDeploymentCreate, HeartbeatRequest


POSTGRES_DSN = os.environ["PURP_TEST_POSTGRES_DSN"]
ENGINE = create_engine(POSTGRES_DSN, pool_pre_ping=True)
assert ENGINE.dialect.name == "postgresql"


@dataclass(frozen=True)
class SeededRuntime:
    owner: str
    agent_id: int
    version_id: int
    deployment_id: int
    credential_id: int | None


def _seed_runtime(*, credential: bool = False) -> SeededRuntime:
    suffix = uuid4().hex
    owner = "0x" + suffix[:40].ljust(40, "0")
    with Session(ENGINE) as session:
        user = User(wallet_address=owner)
        session.add(user)
        session.flush()
        agent = StrategyAgent(
            owner_address=owner,
            owner_wallet_address=owner,
            owner_user_id=user.id,
            name=f"PostgreSQL release {suffix[:8]}",
            slug=f"postgres-release-{suffix}",
        )
        session.add(agent)
        session.flush()
        version = AgentVersion(
            agent_id=agent.id,
            version_number=1,
            runtime_protocol_version="3.0",
            activated_at=datetime.now(timezone.utc),
        )
        session.add(version)
        session.flush()
        agent.current_version_id = version.id
        deployment = AgentDeployment(
            agent_id=agent.id,
            agent_version_id=version.id,
            spec_hash=hashlib.sha256(suffix.encode()).hexdigest(),
            owner_address=owner,
            idempotency_key=f"postgres-release-{suffix}",
            mode="paper",
            environment="paper",
            status="running",
            accepted_runtime_boot_id=f"boot-{suffix}",
            accepted_heartbeat_sequence=8,
        )
        session.add(agent)
        session.add(deployment)
        session.commit()
        session.refresh(agent)
        session.refresh(version)
        session.refresh(deployment)

        credential_id = None
        if credential:
            issued = issue_credential(
                session,
                agent=agent,
                deployment=deployment,
                scopes=["market:read"],
                expires_at=None,
                actor_id=owner,
                idempotency_key=f"postgres-credential-{suffix}",
                registry=PepperRegistry(
                    current_version=1,
                    secrets={1: b"postgres-release-gate-test-pepper"},
                ),
            )
            credential_id = issued.record.id

        return SeededRuntime(
            owner=owner,
            agent_id=agent.id,
            version_id=version.id,
            deployment_id=deployment.id,
            credential_id=credential_id,
        )


def _principal(seed: SeededRuntime) -> RuntimePrincipal:
    assert seed.credential_id is not None
    return RuntimePrincipal(
        credential_id=seed.credential_id,
        key_prefix="releasegate1",
        agent_id=seed.agent_id,
        deployment_id=seed.deployment_id,
        environment="paper",
        scopes=frozenset({"market:read"}),
        agent_version_id=seed.version_id,
        agent_version_number=1,
        protocol_version="3.0",
        sdk_version="0.3.0",
        runtime_version="postgres-release/0.2.0",
    )


def test_postgresql_service_is_real_and_at_migration_head():
    # Derive the target from the repository's migration scripts rather than a
    # manually maintained revision string, so this gate follows the real head
    # across future migrations instead of failing after the next one.
    head = repository_alembic_head()
    with ENGINE.connect() as connection:
        assert connection.dialect.name == "postgresql"
        assert "PostgreSQL" in connection.execute(text("select version()")).scalar_one()
        revision = connection.execute(
            text("select version_num from alembic_version")
        ).scalar_one()
    assert revision == head


def test_postgresql_unique_claim_race_has_one_completed_winner():
    suffix = uuid4().hex
    start = threading.Barrier(2)
    outcomes: list[str] = []
    failures: list[str] = []
    lock = threading.Lock()

    def claim_once() -> None:
        try:
            with Session(ENGINE) as session:
                start.wait(timeout=10)
                claim = claim_idempotency(
                    session,
                    "runtime",
                    suffix,
                    "release.postgres-race",
                    "same-key",
                    {"value": 1},
                )
                complete_idempotency(session, claim, 201, "probe", suffix, {})
                session.commit()
                outcome = "completed"
        except V1Error as error:
            outcome = error.code.value
        except BaseException as error:  # pragma: no cover - reported by assertion
            with lock:
                failures.append(repr(error))
            return
        with lock:
            outcomes.append(outcome)

    workers = [threading.Thread(target=claim_once) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=20)

    assert not failures
    assert all(not worker.is_alive() for worker in workers)
    assert sorted(outcomes) == ["IDEMPOTENCY_REPLAY", "completed"]
    with Session(ENGINE) as session:
        claims = session.exec(
            select(IdempotencyRecord).where(
                IdempotencyRecord.principal_id == suffix,
                IdempotencyRecord.endpoint == "release.postgres-race",
            )
        ).all()
        assert len(claims) == 1
        assert claims[0].status == "completed"


def test_postgresql_equal_heartbeat_sequences_have_one_database_winner():
    seed = _seed_runtime()
    start = threading.Barrier(2)
    outcomes: list[str] = []
    failures: list[str] = []
    lock = threading.Lock()

    def claim_once() -> None:
        try:
            with Session(ENGINE) as session:
                deployment = session.get(AgentDeployment, seed.deployment_id)
                assert deployment is not None
                start.wait(timeout=10)
                try:
                    claim_heartbeat_watermark(
                        session,
                        deployment_id=deployment.id,
                        runtime_boot_id=deployment.accepted_runtime_boot_id,
                        sequence=9,
                        now=database_now(session),
                    )
                    session.commit()
                    outcome = "accepted"
                except V1Error:
                    session.rollback()
                    outcome = "rejected"
        except BaseException as error:  # pragma: no cover - reported by assertion
            with lock:
                failures.append(repr(error))
            return
        with lock:
            outcomes.append(outcome)

    workers = [threading.Thread(target=claim_once) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=20)

    assert not failures
    assert all(not worker.is_alive() for worker in workers)
    assert sorted(outcomes) == ["accepted", "rejected"]
    with Session(ENGINE) as session:
        deployment = session.get(AgentDeployment, seed.deployment_id)
        assert deployment is not None
        assert deployment.accepted_heartbeat_sequence == 9


def test_postgresql_concurrent_deployment_creation_leaves_one_active_runtime():
    seed = _seed_runtime()
    start = threading.Barrier(2)
    outcomes: list[int] = []
    failures: list[str] = []
    lock = threading.Lock()

    def create_once(label: str) -> None:
        try:
            with Session(ENGINE) as session:
                agent = session.get(StrategyAgent, seed.agent_id)
                assert agent is not None
                start.wait(timeout=10)
                created = create_deployment(
                    session,
                    Principal(address=seed.owner, scopes=frozenset({"account:trade"})),
                    agent,
                    DraftDeploymentCreate(
                        agent_version_id=seed.version_id,
                        spec_hash=f"postgres-concurrent-{label}-{uuid4().hex}",
                    ),
                    f"postgres-concurrent-{label}-{uuid4().hex}",
                )
                outcome = created.id
        except BaseException as error:  # pragma: no cover - reported by assertion
            with lock:
                failures.append(repr(error))
            return
        with lock:
            assert outcome is not None
            outcomes.append(outcome)

    workers = [threading.Thread(target=create_once, args=(label,)) for label in ("a", "b")]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=20)

    assert not failures
    assert all(not worker.is_alive() for worker in workers)
    assert len(outcomes) == 2
    with Session(ENGINE) as session:
        deployments = session.exec(
            select(AgentDeployment).where(AgentDeployment.agent_id == seed.agent_id)
        ).all()
    active = [item for item in deployments if item.status not in {"stopped", "killed", "failed"}]
    assert len(active) == 1
    assert active[0].id in outcomes


def test_postgresql_pause_and_heartbeat_race_cannot_restore_owner_paused_authority():
    seed = _seed_runtime(credential=True)
    principal = _principal(seed)
    start = threading.Barrier(2)
    failures: list[str] = []
    lock = threading.Lock()

    def pause_once() -> None:
        try:
            with Session(ENGINE) as session:
                agent = session.get(StrategyAgent, seed.agent_id)
                assert agent is not None
                start.wait(timeout=10)
                transition_owner_deployment(
                    session,
                    Principal(address=seed.owner, scopes=frozenset({"account:trade"})),
                    agent,
                    action="pause",
                    idempotency_key=f"postgres-pause-race-{uuid4().hex}",
                )
        except BaseException as error:  # pragma: no cover - reported by assertion
            with lock:
                failures.append(repr(error))

    def heartbeat_once() -> None:
        try:
            with Session(ENGINE) as session:
                start.wait(timeout=10)
                accept_heartbeat(
                    session,
                    principal,
                    HeartbeatRequest(
                        runtime_boot_id=f"postgres-race-{uuid4().hex}",
                        sequence=1,
                        runtime_status="healthy",
                        runtime_language="python",
                        uptime_seconds=1,
                    ),
                )
        except BaseException as error:  # pragma: no cover - reported by assertion
            with lock:
                failures.append(repr(error))

    workers = [threading.Thread(target=pause_once), threading.Thread(target=heartbeat_once)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=20)

    assert not failures
    assert all(not worker.is_alive() for worker in workers)
    with Session(ENGINE) as session:
        deployment = session.get(AgentDeployment, seed.deployment_id)
        assert deployment is not None
        assert deployment.status == "paused"


def test_postgresql_pause_and_heartbeat_race_never_deadlocks_over_many_iterations():
    """Regression for the pause/heartbeat lock-order deadlock (SQLSTATE 40P01).

    With pause and heartbeat sharing one global lock order (agent -> deployment),
    the race must resolve cleanly every time: no deadlock (or any error) escapes,
    both threads always finish (connections/transactions are released), a
    committed pause is never silently reversed by the racing heartbeat, and the
    deployment is left in a single valid state -- never partial.
    """
    iterations = 20
    for iteration in range(iterations):
        seed = _seed_runtime(credential=True)
        principal = _principal(seed)
        start = threading.Barrier(2)
        failures: list[str] = []
        lock = threading.Lock()

        def pause_once() -> None:
            try:
                with Session(ENGINE) as session:
                    agent = session.get(StrategyAgent, seed.agent_id)
                    assert agent is not None
                    start.wait(timeout=10)
                    transition_owner_deployment(
                        session,
                        Principal(
                            address=seed.owner,
                            scopes=frozenset({"account:trade"}),
                        ),
                        agent,
                        action="pause",
                        idempotency_key=f"postgres-pause-loop-{uuid4().hex}",
                    )
            except BaseException as error:  # pragma: no cover - reported by assertion
                with lock:
                    failures.append(repr(error))

        def heartbeat_once() -> None:
            try:
                with Session(ENGINE) as session:
                    start.wait(timeout=10)
                    accept_heartbeat(
                        session,
                        principal,
                        HeartbeatRequest(
                            runtime_boot_id=f"postgres-loop-{uuid4().hex}",
                            sequence=1,
                            runtime_status="healthy",
                            runtime_language="python",
                            uptime_seconds=1,
                        ),
                    )
            except BaseException as error:  # pragma: no cover - reported by assertion
                with lock:
                    failures.append(repr(error))

        workers = [
            threading.Thread(target=pause_once),
            threading.Thread(target=heartbeat_once),
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=20)

        assert not failures, f"iteration {iteration}: {failures}"
        assert all(not worker.is_alive() for worker in workers), (
            f"iteration {iteration}: a worker hung (transaction not released)"
        )
        with Session(ENGINE) as session:
            deployment = session.get(AgentDeployment, seed.deployment_id)
            assert deployment is not None
            assert deployment.status == "paused", (
                f"iteration {iteration}: heartbeat reversed a committed pause"
            )
            agent = session.get(StrategyAgent, seed.agent_id)
            assert agent is not None and agent.status == "paused", (
                f"iteration {iteration}: agent state is partial/invalid"
            )


def test_postgresql_rotation_lock_mints_one_replacement_without_secret_persistence():
    seed = _seed_runtime(credential=True)
    assert seed.credential_id is not None
    start = threading.Barrier(2)
    outcomes: list[str] = []
    plaintexts: list[str] = []
    failures: list[str] = []
    lock = threading.Lock()
    registry = PepperRegistry(
        current_version=1,
        secrets={1: b"postgres-release-gate-test-pepper"},
    )

    def rotate_once(label: str) -> None:
        try:
            with Session(ENGINE) as session:
                agent = session.get(StrategyAgent, seed.agent_id)
                deployment = session.get(AgentDeployment, seed.deployment_id)
                old_key = session.get(AgentApiKey, seed.credential_id)
                assert agent is not None and deployment is not None and old_key is not None
                start.wait(timeout=10)
                issued = rotate_credential(
                    session,
                    agent=agent,
                    deployment=deployment,
                    old_key=old_key,
                    actor_id=seed.owner,
                    idempotency_key=f"postgres-rotate-{label}-{uuid4().hex}",
                    registry=registry,
                )
                outcome = "rotated"
                plaintext = issued.plaintext
        except V1Error as error:
            outcome = error.code.value
            plaintext = None
        except BaseException as error:  # pragma: no cover - reported by assertion
            with lock:
                failures.append(repr(error))
            return
        with lock:
            outcomes.append(outcome)
            if plaintext is not None:
                plaintexts.append(plaintext)

    workers = [
        threading.Thread(target=rotate_once, args=(label,))
        for label in ("alpha", "beta")
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=20)

    assert not failures
    assert all(not worker.is_alive() for worker in workers)
    assert sorted(outcomes) == ["CREDENTIAL_REVOKED", "rotated"]
    assert len(plaintexts) == 1
    with Session(ENGINE) as session:
        replacements = session.exec(
            select(AgentApiKey).where(AgentApiKey.replaced_key_id == seed.credential_id)
        ).all()
        assert len(replacements) == 1
        persisted = str(
            [
                row.model_dump()
                for row in (
                    replacements
                    + session.exec(
                        select(IdempotencyRecord).where(
                            IdempotencyRecord.endpoint == "credentials.rotate",
                            IdempotencyRecord.principal_id == seed.owner,
                        )
                    ).all()
                    + session.exec(
                        select(AuditEvent).where(
                            AuditEvent.action == "api_key.rotate",
                            AuditEvent.actor_id == seed.owner,
                        )
                    ).all()
                )
            ]
        )
    assert plaintexts[0] not in persisted


def test_postgresql_readiness_finalizers_have_one_guarded_winner():
    seed = _seed_runtime(credential=True)
    principal = _principal(seed)
    with Session(ENGINE) as session:
        run = ReadinessRun(
            agent_id=seed.agent_id,
            deployment_id=seed.deployment_id,
            agent_version_id=seed.version_id,
            credential_id=principal.credential_id,
            protocol_version=principal.protocol_version,
            sdk_version=principal.sdk_version,
            runtime_version=principal.runtime_version,
            validity_fingerprint="release-gate",
        )
        session.add(run)
        session.commit()
        session.refresh(run)
        run_id = run.id

    start = threading.Barrier(2)
    outcomes: list[str] = []
    failures: list[str] = []
    lock = threading.Lock()

    def finalize_once(label: str) -> None:
        try:
            with Session(ENGINE) as session:
                start.wait(timeout=10)
                finalized = finalize_readiness_run(
                    session,
                    principal,
                    run_id,
                    f"postgres-finalize-{label}-{uuid4().hex}",
                    request_id=f"postgres-release-{label}",
                )
                outcome = f"winner:{finalized.status}"
        except V1Error as error:
            outcome = error.code.value
        except BaseException as error:  # pragma: no cover - reported by assertion
            with lock:
                failures.append(repr(error))
            return
        with lock:
            outcomes.append(outcome)

    workers = [
        threading.Thread(target=finalize_once, args=(label,))
        for label in ("alpha", "beta")
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=20)

    assert not failures
    assert all(not worker.is_alive() for worker in workers)
    assert sorted(outcomes) == ["READINESS_RESTRICTED", "winner:failed"]
    with Session(ENGINE) as session:
        claims = session.exec(
            select(IdempotencyRecord).where(
                IdempotencyRecord.endpoint == "runtime.readiness-runs.finalize",
                IdempotencyRecord.principal_id == str(principal.credential_id),
            )
        ).all()
        events = session.exec(
            select(RuntimeEvent).where(
                RuntimeEvent.event_type == "readiness.finalized",
                RuntimeEvent.readiness_run_id == run_id,
            )
        ).all()
        assert len(claims) == 1
        assert claims[0].status == "completed"
        assert len(events) == 1


def test_postgresql_accounting_invariants_are_clean_at_gate_end():
    """Launch smoke: after everything the gate exercised, the books balance.

    An all-vault invariant sweep must return zero findings on the real
    PostgreSQL database at the end of the gate run. Any finding here is a
    release blocker, not a warning.
    """
    from datetime import datetime, timezone

    from app.v1.vaults import invariants

    with Session(ENGINE) as session:
        findings = invariants.run_invariant_checks(
            session, now=datetime.now(timezone.utc)
        )
    assert not findings, [
        f"{finding.check}: {finding.message} {finding.details}" for finding in findings
    ]


def test_postgresql_concurrent_deposits_cannot_overshoot_capacity():
    """Scenario S7 under real row locks: two racing deposits, capacity 1500.

    Exactly one 800-deposit may complete; the loser must see
    ``CAPACITY_EXCEEDED`` after the winner's mint is visible, and the vault
    may never exceed its capacity. This is the property the vault row lock
    exists to provide, so it must be proven on PostgreSQL, not SQLite's
    single writer.
    """
    import threading
    from datetime import datetime, timezone
    from decimal import Decimal

    from app.models import StrategyAgent
    from app.v1.errors import ErrorCode, V1Error
    from app.v1.models import User, Vault
    from app.v1.money import q
    from app.v1.vaults import paper_balances
    from app.v1.vaults.deposits import execute_deposit
    from app.v1.vaults.invariants import run_invariant_checks
    from app.config import settings as app_settings

    tag = uuid4().hex[:10]
    original_flag = app_settings.paper_deposits_enabled
    app_settings.paper_deposits_enabled = True
    try:
        with Session(ENGINE) as session:
            agent = StrategyAgent(
                owner_address=f"0xrace{tag}",
                owner_wallet_address=f"0xrace{tag}",
                name=f"race-{tag}",
                slug=f"race-{tag}",
                status="paper",
            )
            session.add(agent)
            session.flush()
            vault = Vault(
                agent_id=agent.id,
                name=f"race-vault-{tag}",
                mode="paper",
                status="active",
                deposits_enabled=True,
                withdrawals_enabled=True,
                capacity=q(Decimal("1500")),
            )
            session.add(vault)
            session.flush()
            agent.vault_id = vault.id
            session.add(agent)
            users = []
            for index in range(2):
                user = User(wallet_address=f"0xdep{tag}{index}")
                session.add(user)
                session.flush()
                paper_balances.credit(
                    session,
                    user_id=user.id,
                    amount=Decimal("10000"),
                    entry_type="admin_grant",
                    idempotency_key=f"race-seed-{tag}-{index}",
                )
                users.append(user.id)
            vault_id = vault.id
            session.commit()

        outcomes: list[str] = []
        failures: list[str] = []
        barrier = threading.Barrier(2)

        def deposit_once(user_id: int, label: str) -> None:
            try:
                with Session(ENGINE) as session:
                    user = session.get(User, user_id)
                    barrier.wait(timeout=10)
                    try:
                        execute_deposit(
                            session,
                            vault_id=vault_id,
                            user=user,
                            amount=Decimal("800"),
                            idempotency_key=f"race-{tag}-{label}",
                            quoted_share_price=None,
                            now=datetime.now(timezone.utc),
                        )
                        session.commit()
                        outcomes.append("completed")
                    except V1Error as error:
                        session.rollback()
                        outcomes.append(str(error.code))
            except Exception as error:  # noqa: BLE001
                failures.append(f"{label}: {error!r}")

        workers = [
            threading.Thread(target=deposit_once, args=(users[0], "alpha")),
            threading.Thread(target=deposit_once, args=(users[1], "beta")),
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=30)

        assert not failures, failures
        assert sorted(outcomes) == ["CAPACITY_EXCEEDED", "completed"], outcomes
        with Session(ENGINE) as session:
            subject = session.get(Vault, vault_id)
            assert q(subject.net_asset_value) <= q(Decimal("1500"))
            findings = run_invariant_checks(
                session, vault_id=vault_id, now=datetime.now(timezone.utc)
            )
            assert not findings, [f"{f.check}: {f.message}" for f in findings]
    finally:
        app_settings.paper_deposits_enabled = original_flag


def test_postgresql_privy_exchange_same_nonce_race_has_one_winner(monkeypatch):
    """Two concurrent exchanges of the SAME request race on the real Postgres row
    lock (`SELECT ... FOR UPDATE`) + `INSERT ... ON CONFLICT DO NOTHING`: exactly
    one mints a session (200) and exactly one gets the sanitized 401. Nothing is
    mocked -- real nonce load, EIP-191 recovery, binding insert, and commit run
    against Postgres. Bounded repeat to also prove no deadlock/lock-timeout over
    many iterations. Service-level (two independent real Postgres sessions), which
    is faithful and avoids the HTTP mutation middleware; route-level 401-body
    mapping is covered separately in test_privy_exchange.py.
    """
    import json
    import time
    from uuid import uuid4 as _uuid4

    import jwt
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from eth_account import Account
    from eth_account.messages import encode_defunct
    from pydantic import SecretStr

    from app.config import settings
    from app.models import AuthNonce, PrivyIdentity, UserSession
    from app.services import auth as auth_svc
    from app.services.auth import require_principal
    from app.services.privy_exchange import PrivyExchangeError, exchange_privy_session

    # Require a real PostgreSQL DB migrated THROUGH privy0001 -- never SQLite.
    assert ENGINE.dialect.name == "postgresql"
    # Independent, non-tautological head checks: the repository graph must have
    # exactly one head and it must be the expected Stack 1 revision; the DB must
    # be AT that head (which descends through privy0001, so privy_identities exists).
    _repo_heads = set(repository_alembic_heads())
    assert _repo_heads == {"s1identbackfill01"}, f"expected single Stack 1 head, got {sorted(_repo_heads)}"
    with ENGINE.connect() as _conn:
        _db_revision = _conn.execute(text("select version_num from alembic_version")).scalar_one()
    assert _db_revision in _repo_heads  # DB at the single repo head

    priv = ec.generate_private_key(ec.SECP256R1())
    priv_pem = priv.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    pub_pem = priv.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode()
    monkeypatch.setattr(settings, "privy_app_id", "app-race", raising=False)
    monkeypatch.setattr(settings, "privy_verification_key", SecretStr(pub_pem), raising=False)
    monkeypatch.setattr(settings, "privy_auth_enabled", True, raising=False)
    monkeypatch.setattr(settings, "privy_identity_max_age_seconds", 300, raising=False)

    def _sign_token(did, extra=None, sid="sid-race"):
        now = int(time.time())
        payload = {"sub": did, "aud": "app-race", "iss": "privy.io", "iat": now, "exp": now + 600}
        if sid is not None:
            payload["sid"] = sid
        if extra:
            payload.update(extra)
        return jwt.encode(payload, priv_pem, algorithm="ES256")

    rounds = 15
    for _ in range(rounds):
        did = "did:privy:race-" + _uuid4().hex[:12]
        wallet = Account.create()
        addr = wallet.address.lower()
        la = json.dumps([{"type": "wallet", "chain_type": "ethereum", "address": wallet.address}])
        access_token = _sign_token(did)
        identity_token = _sign_token(did, sid=None, extra={"linked_accounts": la})

        with Session(ENGINE) as setup:
            nonce, record = auth_svc.issue_nonce(setup, wallet.address)
        signature = Account.sign_message(
            encode_defunct(text=record.message), wallet.key
        ).signature.hex()

        start = threading.Barrier(2)
        results: list[str] = []
        won_tokens: list[str] = []
        failures: list[str] = []
        lock = threading.Lock()

        def exchange_once() -> None:
            try:
                with Session(ENGINE) as session:  # independent session + connection
                    start.wait(timeout=10)
                    raw, _us = exchange_privy_session(
                        session,
                        address=wallet.address,
                        nonce=nonce,
                        signature=signature,
                        access_token=access_token,
                        identity_token=identity_token,
                    )
                with lock:
                    results.append("session")
                    won_tokens.append(raw)
            except PrivyExchangeError as error:
                # sanitized: fixed 401, canonical message, no secret value
                with lock:
                    results.append(error.code)
                    if not (
                        error.status_code == 401
                        and error.code == "AUTHENTICATION_FAILED"
                        and error.message == "Authentication failed"
                        and error.reason == "authentication_failed"
                        and error.__cause__ is None
                    ):
                        failures.append(f"unsanitized error: {error!r}")
                    surface = f"{error} {error!r} {error.reason}"
                    for secret in (access_token, identity_token, signature, did, addr):
                        if secret in surface:
                            failures.append("secret leaked in exchange error surface")
            except BaseException as error:  # pragma: no cover - reported by assertion
                with lock:
                    failures.append(repr(type(error).__name__))  # type only; no value

        workers = [threading.Thread(target=exchange_once) for _ in range(2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=20)

        assert not failures, failures
        assert all(not worker.is_alive() for worker in workers)  # no deadlock / lock timeout
        assert sorted(results) == ["AUTHENTICATION_FAILED", "session"]  # one 200, one 401

        # post-race authoritative DB state
        with Session(ENGINE) as session:
            bindings = session.exec(
                select(PrivyIdentity).where(PrivyIdentity.privy_user_id == did)
            ).all()
            assert len(bindings) == 1 and bindings[0].primary_wallet_address == addr
            sessions = session.exec(
                select(UserSession).where(UserSession.address == addr)
            ).all()
            assert len(sessions) == 1
            logins = session.exec(
                select(AuditEvent).where(
                    AuditEvent.action == "auth.privy.login", AuditEvent.actor_address == addr
                )
            ).all()
            assert len(logins) == 1
            mismatches = session.exec(
                select(AuditEvent).where(
                    AuditEvent.action == "auth.privy.primary_mismatch",
                    AuditEvent.actor_address == addr,
                )
            ).all()
            assert len(mismatches) == 0
            nonce_row = session.exec(
                select(AuthNonce).where(AuthNonce.nonce_hash == auth_svc._hash(nonce))
            ).first()
            assert nonce_row.used_at is not None

        # the winning Purp token authenticates via the /auth/me dependency
        with Session(ENGINE) as session:
            principal = require_principal(
                authorization=f"Bearer {won_tokens[0]}", session=session
            )
            assert principal.address == addr
