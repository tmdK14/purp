"""Cross-service build-provenance checks (Plan 6A §9 items 1-2).

The live readiness gate must FAIL when any of api / signer / worker report a
different ``source_git_sha`` (a stale worker is the canonical case), and PASS
only when all three agree with matching runtime trees. These tests drive the
real ``_build_provenance_check`` with a fake probe (no network).
"""
from __future__ import annotations

import importlib.util
import pathlib
import sys

_MOD_PATH = (
    pathlib.Path(__file__).resolve().parents[2]
    / "scripts"
    / "check_live_testnet_readiness.py"
)
_spec = importlib.util.spec_from_file_location("_readiness_provenance_mod", _MOD_PATH)
readiness = importlib.util.module_from_spec(_spec)
# Register before exec so dataclass(slots=True) can resolve its own module.
sys.modules[_spec.name] = readiness
_spec.loader.exec_module(readiness)

SHA_A = "a" * 40
SHA_B = "b" * 40


class _FakeResp:
    def __init__(self, body):
        self._body = body

    def json(self):
        return self._body


class _FakeProbe:
    """Serves /health/build (api) and /readiness (signer) with configurable shas."""

    def __init__(self, api_sha, signer_sha, api_tree=True, signer_tree=True):
        self._api_sha = api_sha
        self._signer_sha = signer_sha
        self._api_tree = api_tree
        self._signer_tree = signer_tree

    def get(self, url):
        if url.endswith("/health/build"):
            return _FakeResp(
                {"build": {"source_git_sha": self._api_sha}, "tree_match": self._api_tree}
            )
        if url.endswith("/readiness"):
            return _FakeResp(
                {
                    "build": {"source_git_sha": self._signer_sha},
                    "build_tree_match": self._signer_tree,
                }
            )
        raise AssertionError(f"unexpected probe url: {url}")


def _cfg():
    return readiness.ReadinessConfig(
        signer_base_url="http://signer", api_base_url="http://api"
    )


def test_provenance_passes_when_all_three_shas_agree():
    check = readiness._build_provenance_check(
        _FakeProbe(SHA_A, SHA_A), _cfg(), worker_status_ok=True, worker_source_sha=SHA_A
    )
    assert check.status == readiness.PASS
    assert SHA_A[:8] in check.reason


def test_provenance_fails_on_stale_worker_sha():
    # §9(1): worker still reports an older SHA than api/signer -> FAIL.
    check = readiness._build_provenance_check(
        _FakeProbe(SHA_A, SHA_A), _cfg(), worker_status_ok=True, worker_source_sha=SHA_B
    )
    assert check.status == readiness.FAIL
    assert "worker/api source_git_sha mismatch" in check.reason


def test_provenance_fails_on_signer_api_mismatch():
    check = readiness._build_provenance_check(
        _FakeProbe(SHA_A, SHA_B), _cfg(), worker_status_ok=True, worker_source_sha=SHA_A
    )
    assert check.status == readiness.FAIL
    assert "signer/api source_git_sha mismatch" in check.reason


def test_provenance_restored_after_worker_realigned():
    # §9(2): once the worker is redeployed at the same SHA, provenance PASSES.
    stale = readiness._build_provenance_check(
        _FakeProbe(SHA_A, SHA_A), _cfg(), worker_status_ok=True, worker_source_sha=SHA_B
    )
    assert stale.status == readiness.FAIL
    realigned = readiness._build_provenance_check(
        _FakeProbe(SHA_A, SHA_A), _cfg(), worker_status_ok=True, worker_source_sha=SHA_A
    )
    assert realigned.status == readiness.PASS


def test_provenance_fails_when_worker_unavailable():
    check = readiness._build_provenance_check(
        _FakeProbe(SHA_A, SHA_A), _cfg(), worker_status_ok=False, worker_source_sha=None
    )
    assert check.status == readiness.FAIL
    assert "worker provenance unavailable" in check.reason
