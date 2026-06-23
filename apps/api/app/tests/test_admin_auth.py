"""Abuse-guard tests for the collection endpoints.

/jobs/collect-once triggers a blocking multi-venue scrape, so it must be
admin-only — never open to anonymous callers (amplification / exchange-ban risk).
"""
from __future__ import annotations

import pytest
from fastapi import HTTPException

from app import config
from app.main import require_admin


def test_disabled_when_no_token_configured(monkeypatch):
    monkeypatch.setattr(config.settings, "admin_token", "")
    with pytest.raises(HTTPException) as exc:
        require_admin(x_admin_token="anything")
    assert exc.value.status_code == 503  # closed by default, not open


def test_rejects_wrong_token(monkeypatch):
    monkeypatch.setattr(config.settings, "admin_token", "s3cret")
    with pytest.raises(HTTPException) as exc:
        require_admin(x_admin_token="nope")
    assert exc.value.status_code == 403


def test_accepts_correct_token(monkeypatch):
    monkeypatch.setattr(config.settings, "admin_token", "s3cret")
    assert require_admin(x_admin_token="s3cret") is None
