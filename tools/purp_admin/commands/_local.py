"""Shared helpers for the WS4 *local direct-execution* commands.

Unlike every other ``purp-admin`` command (which is a pure HTTP client for the
admin API), the WS4 ``backup`` / ``restore`` / ``recovery`` commands operate on
a database directly: they shell out to ``pg_dump``/``pg_restore`` and/or open a
read-only DB session. They are therefore CLI-only and never reachable through
the public SDK or browser UI.

Because these commands import the backend application package (``app.config``,
``app.database``, the recovery suite), and the CLI lives at the repo root while
the backend lives under ``apps/api``, :func:`ensure_app_on_path` makes the
backend importable when the tool is invoked as ``python -m purp_admin`` from the
repo root. Tests already run with ``apps/api`` importable, so it is a no-op
there.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from urllib.parse import urlsplit

# tools/purp_admin/commands/_local.py -> parents[3] is the repo root.
_REPO_ROOT = Path(__file__).resolve().parents[3]
_APPS_API = _REPO_ROOT / "apps" / "api"

_LOCAL_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1", ""})


class LocalCommandError(RuntimeError):
    """A local command was misused (bad target, missing confirmation, etc.)."""


def ensure_app_on_path() -> None:
    """Make the backend application importable from a repo-root invocation."""
    path = str(_APPS_API)
    if path not in sys.path:
        sys.path.insert(0, path)


def resolve_database_url(explicit: str | None) -> str:
    """Return the explicit ``--database-url`` or the backend's configured URL."""
    if explicit:
        return explicit
    ensure_app_on_path()
    from app.config import settings

    return settings.database_url


def resolve_backup_dir(explicit: str | None) -> str:
    if explicit:
        return explicit
    ensure_app_on_path()
    from app.config import settings

    return settings.backup_dir


def _is_local_db(url: str) -> bool:
    parts = urlsplit(url)
    if parts.scheme.startswith("sqlite"):
        return True
    return (parts.hostname or "").lower() in _LOCAL_HOSTNAMES


def require_environment_for_db(url: str, args: argparse.Namespace) -> None:
    """Fail-closed environment gate for a DB-targeting local command.

    Mirrors the HTTP CLI's stance: an obviously-local target (sqlite or a
    loopback host) infers ``development`` and needs no flag; anything else
    REQUIRES an explicit ``--environment``; a ``production`` target additionally
    requires the literal ``--environment production`` and a confirmation. The
    resolved target is always printed with credentials redacted by the caller.
    """
    environment = getattr(args, "environment", None)
    if _is_local_db(url):
        return
    if not environment:
        raise LocalCommandError(
            "refusing to act against a non-local database without an explicit "
            "--environment (development|staging|production)"
        )
    # WS4 review fix (spec §7: --environment must match resolved config). When
    # the CLI itself runs inside a real deployed environment (its resolved
    # PURP_ENVIRONMENT is not "development"), a mislabeled --environment is
    # rejected -- this closes the "label a production host 'staging' to dodge the
    # confirm gate" hole. On a plain development workstation (env=development)
    # the operator's declared --environment is trusted, as before.
    ensure_app_on_path()
    try:
        from app.config import settings as _settings

        host_env = _settings.environment
    except Exception:  # pragma: no cover - config import is environment-specific
        host_env = "development"
    if host_env != "development" and environment != host_env:
        raise LocalCommandError(
            f"--environment {environment!r} conflicts with the host's resolved "
            f"PURP_ENVIRONMENT {host_env!r}"
        )
    if environment == "production" and not _confirmed(args):
        raise LocalCommandError(
            "a production target requires --confirm (or --yes) in addition to "
            "--environment production"
        )


def _confirmed(args: argparse.Namespace) -> bool:
    return bool(getattr(args, "confirm", False))


def require_reason(args: argparse.Namespace) -> str:
    reason = (getattr(args, "reason", None) or "").strip()
    if not reason:
        raise LocalCommandError("--reason is required and must be non-empty")
    return reason
