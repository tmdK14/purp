"""Tests for ``/health/build`` provenance + artifact self-verification.

The endpoint is always ``200`` (evidence for the readiness gate, not a gate),
so the assertions target ``tree_match`` and the sanitized passthrough fields.
Three cases: the committed null placeholder (no attestation -> no match), a
build_info whose ``tree_sha256`` equals the real runtime hash (match), and a
missing file (build null -> no match).
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.ops import build_health
from app.ops.artifact_hash import tree_sha256


@pytest.fixture()
def client():
    return TestClient(app)


def test_build_health_placeholder_does_not_match(client, monkeypatch):
    # Default path: the committed fail-closed placeholder (all null values).
    monkeypatch.delenv("PURP_BUILD_INFO_PATH", raising=False)

    response = client.get("/health/build")

    assert response.status_code == 200
    body = response.json()
    assert body["build"] is not None
    assert body["build"]["source_git_sha"] is None
    assert body["build"]["tree_sha256"] is None
    assert body["runtime_tree_file_count"] > 0
    assert body["tree_match"] is False


def test_build_health_matching_tree(client, monkeypatch, tmp_path):
    # A build_info whose tree_sha256 is the *actual* runtime hash must match.
    runtime_hash, _count = tree_sha256(build_health.APPS_API_ROOT)
    build_info = tmp_path / "build_info.json"
    build_info.write_text(
        json.dumps(
            {
                "schema": "purp-build-info/v1",
                "service_root": "apps/api",
                "source_git_sha": "abc123",
                "build_timestamp_utc": "2026-08-05T00:00:00Z",
                "tree_sha256": runtime_hash,
                "migration_head": "live06plan6a",
                "no_paper_active_violations": 0,
                "no_paper_files_scanned": 10,
                "scanner_sha256": "deadbeef",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("PURP_BUILD_INFO_PATH", str(build_info))

    response = client.get("/health/build")

    assert response.status_code == 200
    body = response.json()
    assert body["build"]["source_git_sha"] == "abc123"
    assert body["runtime_tree_sha256"] == runtime_hash
    assert body["tree_match"] is True


def test_build_health_missing_file(client, monkeypatch, tmp_path):
    monkeypatch.setenv("PURP_BUILD_INFO_PATH", str(tmp_path / "does_not_exist.json"))

    response = client.get("/health/build")

    assert response.status_code == 200
    body = response.json()
    assert body["build"] is None
    assert body["tree_match"] is False


def test_build_health_response_hides_secrets(client, monkeypatch):
    monkeypatch.delenv("PURP_BUILD_INFO_PATH", raising=False)

    body = client.get("/health/build").text

    assert "postgres://" not in body
    assert "redis://" not in body
