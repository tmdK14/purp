"""Canonical /readiness v2 contract tests (build provenance + self-verification).

The readiness probe is UNAUTHENTICATED and must expose only sanitized metadata
(booleans, content hashes, pinned constants, passthrough build provenance) — never
the private key, the internal token, a signature, or wallet material. These tests
pin the exact v2 schema the readiness probe consumes and prove no secret leaks.
"""
import hashlib
import json
import os
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("PURP_SIGNER_INTERNAL_TOKEN", "test-token")

from fastapi.testclient import TestClient  # noqa: E402
import app.main as signer_main  # noqa: E402
from app.main import app  # noqa: E402

c = TestClient(app)

# The service root (dir containing app/ and build_info.json), derived exactly like
# the service does: <root>/app/main.py -> parents[1].
_SERVICE_ROOT = Path(signer_main.__file__).resolve().parents[1]

# Every canonical v2 field and its expected python type(s). ``type(None)`` in a
# tuple marks a nullable field.
_V2_TYPES = {
    "schema_version": (int,),
    "service": (str,),
    "ready": (bool,),
    "reason": (str, type(None)),
    "submission_enabled": (bool,),
    "venue_facts_verified": (bool,),
    "api_key_configured": (bool,),
    "account_index_configured": (bool,),
    "api_key_index_configured": (bool,),
    "sdk_distribution": (str, type(None)),
    "sdk_version": (str, type(None)),
    "native_signer_loaded": (bool,),
    "native_signer_sha256": (str, type(None)),
    "environment_profile": (str, type(None)),
    "signing_domain_chain_id": (int, type(None)),
    "build": (dict, type(None)),
    "build_tree_match": (bool,),
    "custody": (dict,),
}

# Sanitized custody sub-schema: booleans, a backend label, a pinned version, and a
# NON-secret KEK fingerprint only (never the KEK or any key material).
_CUSTODY_TYPES = {
    "storage_backend": (str,),
    "format_version": (int,),
    "volume_present": (bool,),
    "kek_present": (bool,),
    "kek_id": (str, type(None)),
    "encrypted_key_present": (bool,),
    "key_fingerprints": (list,),
    "durable_enabled": (bool,),
}


def _independent_tree_sha256(root: Path) -> str:
    """Re-implement the canonical tree hash to cross-check the service's version."""
    app_dir = root / "app"
    files = sorted(
        (p for p in app_dir.rglob("*.py") if p.is_file()),
        key=lambda p: p.relative_to(root).as_posix(),
    )
    lines = []
    for path in files:
        rel = path.relative_to(root).as_posix()
        data = path.read_bytes().replace(b"\r", b"")
        lines.append(f"{hashlib.sha256(data).hexdigest()}  {rel}\n")
    return hashlib.sha256("".join(lines).encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# A1: every canonical field present with the right type in a bare environment.
# --------------------------------------------------------------------------- #
def test_readiness_v2_bare_environment_schema(monkeypatch):
    for env in (
        "PURP_LIGHTER_SUBMISSION_ENABLED",
        "PURP_LIGHTER_VENUE_FACTS_VERIFIED",
        "LIGHTER_API_PRIVATE_KEY",
        "PURP_LIGHTER_FENCED_ACCOUNT_INDEX",
        "PURP_LIGHTER_FENCED_API_KEY_INDEX",
        "PURP_LIGHTER_FENCED_MARKET_INDEX",
        "PURP_BUILD_INFO_PATH",
        "PURP_SIGNER_DURABLE_CUSTODY",
        "PURP_SIGNER_CUSTODY_DIR",
        "PURP_SIGNER_MASTER_KEK",
        "PURP_LIGHTER_ENVIRONMENT",
        "PURP_LIGHTER_MAINNET_ENABLED",
    ):
        monkeypatch.delenv(env, raising=False)

    j = c.get("/readiness").json()

    # Exactly the canonical field set (no extra, no missing).
    assert set(j.keys()) == set(_V2_TYPES.keys())
    for field, types in _V2_TYPES.items():
        assert isinstance(j[field], types), f"{field}={j[field]!r} not {types}"

    # Custody sub-object: exact sanitized key set with the right types.
    custody = j["custody"]
    assert set(custody.keys()) == set(_CUSTODY_TYPES.keys())
    for field, types in _CUSTODY_TYPES.items():
        assert isinstance(custody[field], types), f"custody.{field}={custody[field]!r} not {types}"
    # Bare env: durable custody is off and no volume/KEK are configured.
    assert custody["durable_enabled"] is False
    assert custody["storage_backend"] == "railway-volume-aesgcm-envelope/v1"
    assert custody["format_version"] == 1

    assert j["schema_version"] == 2
    assert j["service"] == "purp-lighter-signer"
    assert j["ready"] is False
    assert j["reason"] == "LIGHTER_ROBINHOOD_VENUE_FACTS_UNVERIFIED"
    assert j["api_key_configured"] is False
    assert j["account_index_configured"] is False
    assert j["api_key_index_configured"] is False
    # Pinned-constant coupling: chain id is present iff the profile resolved.
    if j["environment_profile"] == "robinhood_testnet":
        assert j["signing_domain_chain_id"] == 300
    else:
        assert j["environment_profile"] is None
        assert j["signing_domain_chain_id"] is None


# --------------------------------------------------------------------------- #
# A2: fence + secret env reflect as booleans; NO secret ever leaks into the body.
# --------------------------------------------------------------------------- #
def test_readiness_reflects_config_without_leaking_secrets(monkeypatch):
    dummy_key = "DUMMY_PRIVATE_KEY_ffffffffffffffffffffffffffffffffffffff"
    dummy_token = "DUMMY_INTERNAL_TOKEN_zzzzzzzzzzzzzzzzzzzzzzzz"
    monkeypatch.setenv("PURP_LIGHTER_FENCED_ACCOUNT_INDEX", "7")
    monkeypatch.setenv("PURP_LIGHTER_FENCED_API_KEY_INDEX", "3")
    monkeypatch.setenv("LIGHTER_API_PRIVATE_KEY", dummy_key)
    monkeypatch.setenv("PURP_SIGNER_INTERNAL_TOKEN", dummy_token)

    resp = c.get("/readiness")
    j = resp.json()

    assert j["account_index_configured"] is True
    assert j["api_key_index_configured"] is True
    assert j["api_key_configured"] is True
    # The secrets themselves are NEVER present anywhere in the serialized response.
    assert dummy_key not in resp.text
    assert dummy_token not in resp.text


def test_readiness_configured_indices_require_int(monkeypatch):
    # Non-integer fence values must NOT count as configured (fail-closed parse).
    monkeypatch.setenv("PURP_LIGHTER_FENCED_ACCOUNT_INDEX", "not-an-int")
    monkeypatch.delenv("PURP_LIGHTER_FENCED_API_KEY_INDEX", raising=False)
    j = c.get("/readiness").json()
    assert j["account_index_configured"] is False
    assert j["api_key_index_configured"] is False


# --------------------------------------------------------------------------- #
# A3: build passthrough + tree self-verification.
# --------------------------------------------------------------------------- #
def test_build_tree_match_true_when_hash_matches(monkeypatch, tmp_path):
    computed = _independent_tree_sha256(_SERVICE_ROOT)
    info = {
        "schema": "purp-build-info/v1",
        "service_root": "services/purp-lighter-signer",
        "source_git_sha": "a" * 40,
        "build_timestamp_utc": "2026-08-05T00:00:00Z",
        "tree_sha256": computed,
        "migration_head": "deadbeef",
        "no_paper_active_violations": 0,
        "no_paper_files_scanned": 123,
        "scanner_sha256": "b" * 64,
        "_note": "test",
    }
    path = tmp_path / "match_build_info.json"
    path.write_text(json.dumps(info), encoding="utf-8")
    monkeypatch.setenv("PURP_BUILD_INFO_PATH", str(path))

    j = c.get("/readiness").json()
    assert j["build_tree_match"] is True
    assert j["build"] is not None
    # Only the whitelisted value fields are passed through (migration_head/_note out).
    assert set(j["build"].keys()) == {
        "schema",
        "service_root",
        "source_git_sha",
        "build_timestamp_utc",
        "tree_sha256",
        "no_paper_active_violations",
        "no_paper_files_scanned",
        "scanner_sha256",
    }
    assert j["build"]["tree_sha256"] == computed
    assert j["build"]["source_git_sha"] == "a" * 40


def test_build_tree_match_false_on_wrong_hash(monkeypatch, tmp_path):
    info = {
        "schema": "purp-build-info/v1",
        "service_root": "services/purp-lighter-signer",
        "source_git_sha": None,
        "build_timestamp_utc": None,
        "tree_sha256": "0" * 64,  # deliberately wrong
        "no_paper_active_violations": None,
        "no_paper_files_scanned": None,
        "scanner_sha256": None,
    }
    path = tmp_path / "wrong_build_info.json"
    path.write_text(json.dumps(info), encoding="utf-8")
    monkeypatch.setenv("PURP_BUILD_INFO_PATH", str(path))

    j = c.get("/readiness").json()
    assert j["build"] is not None
    assert j["build_tree_match"] is False


def test_build_none_when_file_absent(monkeypatch, tmp_path):
    absent = tmp_path / "does_not_exist_build_info.json"
    monkeypatch.setenv("PURP_BUILD_INFO_PATH", str(absent))
    j = c.get("/readiness").json()
    assert j["build"] is None
    assert j["build_tree_match"] is False


def test_placeholder_build_info_fails_closed(monkeypatch, tmp_path):
    # The committed placeholder carries null value fields -> match is False.
    info = {
        "schema": "purp-build-info/v1",
        "service_root": "services/purp-lighter-signer",
        "source_git_sha": None,
        "build_timestamp_utc": None,
        "tree_sha256": None,
        "no_paper_active_violations": None,
        "no_paper_files_scanned": None,
        "scanner_sha256": None,
    }
    path = tmp_path / "placeholder_build_info.json"
    path.write_text(json.dumps(info), encoding="utf-8")
    monkeypatch.setenv("PURP_BUILD_INFO_PATH", str(path))
    j = c.get("/readiness").json()
    assert j["build"] is not None
    assert j["build"]["tree_sha256"] is None
    assert j["build_tree_match"] is False


# --------------------------------------------------------------------------- #
# A4/A5: sdk + native-signer fields (tolerant of install state in the test env).
# --------------------------------------------------------------------------- #
def test_sdk_distribution_fields_are_consistent():
    j = c.get("/readiness").json()
    assert "sdk_distribution" in j and "sdk_version" in j
    try:
        installed = version("lighter-sdk")
    except PackageNotFoundError:
        installed = None
    if installed is not None:
        assert j["sdk_distribution"] == "lighter-sdk"
        assert j["sdk_version"] == installed
    else:
        assert j["sdk_distribution"] is None
        assert j["sdk_version"] is None


def test_native_signer_fields_are_consistent():
    j = c.get("/readiness").json()
    assert "native_signer_loaded" in j and "native_signer_sha256" in j
    assert isinstance(j["native_signer_loaded"], bool)
    if j["native_signer_loaded"]:
        sha = j["native_signer_sha256"]
        assert isinstance(sha, str) and len(sha) == 64
        int(sha, 16)  # 64-hex
    else:
        assert j["native_signer_sha256"] is None
