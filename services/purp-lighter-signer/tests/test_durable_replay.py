"""Durable replay / idempotency guard on the signer volume (GAP 2).

The replay guard must survive a process restart / a second replica so exactly-once
is preserved and a duplicate order can never be submitted. These tests prove:

  * a durable marker survives a simulated process restart (a fresh guard over the
    SAME volume still rejects a replay of the same key);
  * TTL pruning removes stale markers and keeps recent ones (bounded footprint);
  * the persisted artifact holds NO order payload / signature / key material — a
    hashed key + timestamp only;
  * two simultaneous reservations of the same key resolve to exactly one accept;
  * with durable custody disabled the guard degrades to the in-memory behaviour
    (a testnet signer without a volume still gets per-process protection);
  * the HTTP /v1/order replay contract (first reserved -> later 409) holds durably.
"""
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("PURP_SIGNER_INTERNAL_TOKEN", "test-token")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import custody  # noqa: E402
from app import main  # noqa: E402
from app.main import app  # noqa: E402

c = TestClient(app)
TOK = {"x-internal-token": "test-token"}
_n = [0]


def _key(prefix="idem"):
    _n[0] += 1
    return f"{prefix}-{_n[0]}-{time.time_ns()}"


@pytest.fixture(autouse=True)
def _reset_guard_cache():
    """Reset the cached durable guard so each test rebuilds over its own tmp dir."""
    main._REPLAY_GUARD = None
    main._REPLAY_GUARD_DIR = None
    yield
    main._REPLAY_GUARD = None
    main._REPLAY_GUARD_DIR = None


# --------------------------------------------------------------------------- #
# DurableReplayGuard unit behaviour
# --------------------------------------------------------------------------- #
def test_first_reserve_true_replay_false(tmp_path):
    guard = custody.DurableReplayGuard(str(tmp_path))
    k = _key()
    assert guard.check_and_reserve(k) is True
    assert guard.check_and_reserve(k) is False


def test_replay_survives_simulated_restart(tmp_path):
    k = _key()
    # "Process 1" reserves the key.
    assert custody.DurableReplayGuard(str(tmp_path)).check_and_reserve(k) is True
    # "Process 2" — a brand-new guard over the SAME volume — sees it as a replay.
    assert custody.DurableReplayGuard(str(tmp_path)).check_and_reserve(k) is False


def test_distinct_keys_are_independent(tmp_path):
    guard = custody.DurableReplayGuard(str(tmp_path))
    assert guard.check_and_reserve(_key("a")) is True
    assert guard.check_and_reserve(_key("b")) is True


def test_ttl_prunes_old_keeps_recent(tmp_path):
    # A 1-hour TTL; then age one marker well past it and keep another recent.
    guard = custody.DurableReplayGuard(str(tmp_path), ttl_seconds=3600)
    old_key = _key("old")
    recent_key = _key("recent")
    assert guard.check_and_reserve(old_key) is True
    assert guard.check_and_reserve(recent_key) is True

    # Age the OLD marker by rewriting its stored epoch to two hours ago.
    marker_dir = tmp_path / custody.REPLAY_SUBDIR
    old_path = marker_dir / f"idem-{_sha(old_key)}.json"
    rec = json.loads(old_path.read_text(encoding="utf-8"))
    rec["created_at_epoch"] = int(time.time()) - 2 * 3600
    old_path.write_text(json.dumps(rec, separators=(",", ":"), sort_keys=True), encoding="utf-8")
    # Also push its mtime back so the mtime fallback agrees.
    past = time.time() - 2 * 3600
    os.utime(old_path, (past, past))

    # Any reservation triggers a prune pass.
    guard.check_and_reserve(_key("trigger"))

    assert not old_path.exists(), "stale marker should have been pruned"
    assert (marker_dir / f"idem-{_sha(recent_key)}.json").exists(), "recent marker must remain"
    # The pruned old key is now reservable again (its marker is gone).
    assert guard.check_and_reserve(old_key) is True


def test_persisted_artifact_has_no_payload_or_secret(tmp_path):
    guard = custody.DurableReplayGuard(str(tmp_path))
    secret_looking_key = "idem-with-embedded-SECRET-0xdeadbeefcafef00d"
    guard.check_and_reserve(secret_looking_key)
    marker_dir = tmp_path / custody.REPLAY_SUBDIR
    markers = list(marker_dir.glob("idem-*.json"))
    assert len(markers) == 1
    raw = markers[0].read_text(encoding="utf-8")
    rec = json.loads(raw)
    # Only a hashed key + timestamps — never the raw key, a payload, or a signature.
    assert set(rec) == {"key_sha256", "created_at_utc", "created_at_epoch"}
    assert rec["key_sha256"] == _sha(secret_looking_key)
    assert secret_looking_key not in raw
    assert "SECRET" not in raw
    assert "0xdeadbeefcafef00d" not in raw


def test_concurrent_reserve_exactly_one_accept(tmp_path):
    guard = custody.DurableReplayGuard(str(tmp_path))
    k = _key("race")

    def _attempt(_):
        return guard.check_and_reserve(k)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_attempt, range(8)))
    assert sum(1 for r in results if r) == 1, f"exactly one accept expected, got {results}"


def test_build_replay_guard_unconfigured_fails_closed(monkeypatch):
    monkeypatch.delenv(custody.ENV_CUSTODY_DIR, raising=False)
    with pytest.raises(custody.CustodyError):
        custody.build_replay_guard()


# --------------------------------------------------------------------------- #
# main.py wiring: durable when enabled, in-memory fallback otherwise
# --------------------------------------------------------------------------- #
def test_reserve_uses_durable_when_enabled(monkeypatch, tmp_path):
    monkeypatch.setenv("PURP_SIGNER_DURABLE_CUSTODY", "true")
    monkeypatch.setenv("PURP_SIGNER_CUSTODY_DIR", str(tmp_path))
    k = _key()
    assert main._reserve_idempotency_key(k) is True
    assert main._reserve_idempotency_key(k) is False
    # It was recorded on the volume, NOT in the in-memory set.
    assert k not in main._SEEN_KEYS
    assert list((tmp_path / custody.REPLAY_SUBDIR).glob("idem-*.json"))


def test_reserve_falls_back_to_memory_when_disabled(monkeypatch):
    monkeypatch.delenv("PURP_SIGNER_DURABLE_CUSTODY", raising=False)
    k = _key()
    assert main._reserve_idempotency_key(k) is True
    assert main._reserve_idempotency_key(k) is False
    assert k in main._SEEN_KEYS  # in-memory guard used


def test_http_replay_durable_survives_restart(monkeypatch, tmp_path):
    monkeypatch.setenv("PURP_SIGNER_DURABLE_CUSTODY", "true")
    monkeypatch.setenv("PURP_SIGNER_CUSTODY_DIR", str(tmp_path))
    monkeypatch.delenv("LIGHTER_API_PRIVATE_KEY", raising=False)
    k = _key("http")
    body = _order(idempotency_key=k)

    # First call reserves the key (then fails closed on the arming/key gates: 503).
    first = c.post("/v1/order", json=body, headers=TOK)
    assert first.status_code == 503
    assert k not in main._SEEN_KEYS  # reserved durably, not in memory

    # Simulate a process restart: drop the cached guard so it is rebuilt from disk.
    main._REPLAY_GUARD = None
    main._REPLAY_GUARD_DIR = None

    second = c.post("/v1/order", json=_order(idempotency_key=k), headers=TOK)
    assert second.status_code == 409  # replay recognised from the durable volume


def _sha(key: str) -> str:
    import hashlib

    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _order(operation="cancel_order", environment="testnet", expires_in_ms=60_000,
           fencing_token=1, idempotency_key=None):
    return {
        "operation": operation, "environment": environment, "agent_id": 1,
        "lighter_account_index": 10, "api_key_index": 0, "market_id": 1, "payload": {},
        "request_id": "r1", "idempotency_key": idempotency_key or _key(),
        "fencing_token": fencing_token, "expires_at_ms": int(time.time() * 1000) + expires_in_ms,
    }
