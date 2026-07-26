"""Pure backup logic for the internal ``purp-admin`` CLI (Phase 6 WS4 Task B).

This module is deliberately free of ``argparse`` and of any live subprocess
execution. It builds the *argument vectors* for ``pg_dump``/``pg_restore`` and
computes checksums/metadata, so the argv construction can be unit-tested by
asserting the exact list without ever spawning a real process (no Postgres
server or ``pg_dump`` binary is required to test this file).

Security invariants (binding):

* **No password ever appears in an argv.** Connection arguments are built from
  a URL with the password stripped (:func:`strip_password`); the password must
  be supplied out-of-band through ``PGPASSWORD`` or a ``~/.pgpass`` entry.
* **No credential is ever logged or embedded in a report.** :func:`redact_url`
  returns only ``scheme://user@host:port/dbname`` with the password removed.
* Subprocess callers must use argument **lists** (never a shell string /
  ``shell=True``); every builder here returns ``list[str]``.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

__all__ = [
    "BackupKind",
    "BackupMetadata",
    "VerifyResult",
    "redact_url",
    "strip_password",
    "build_pg_dump_argv",
    "build_pg_restore_argv",
    "sha256_file",
    "write_metadata",
    "read_metadata",
    "compute_metadata",
    "verify_backup",
]


class BackupKind(StrEnum):
    """What a dump contains. Mirrors ``pg_dump``'s content selectors."""

    full = "full"
    schema = "schema"
    data = "data"


# ---------------------------------------------------------------------------
# URL handling. Every password-bearing value is neutralised here so nothing
# downstream (argv, logs, reports) can leak a credential.
# ---------------------------------------------------------------------------


def _rebuild_netloc(*, user: str | None, host: str | None, port: int | None,
                    password: str | None) -> str:
    """Reassemble a ``user[:pass]@host[:port]`` netloc from parts."""
    userinfo = ""
    if user:
        userinfo = user
        if password:
            userinfo += f":{password}"
    hostpart = host or ""
    if port is not None:
        hostpart += f":{port}"
    if userinfo:
        return f"{userinfo}@{hostpart}"
    return hostpart


def strip_password(url: str) -> str:
    """Return ``url`` with any password removed but everything else intact.

    Used to build ``--dbname=`` argv safely: the connection string keeps the
    user/host/port/dbname so libpq can still connect, while the secret is
    delegated to ``PGPASSWORD``/``.pgpass``. SQLite URLs carry no password and
    are returned unchanged.
    """
    parts = urlsplit(url)
    if parts.password is None and "@" not in parts.netloc:
        # No credentials present (covers sqlite:///path and passwordless URLs).
        return url
    netloc = _rebuild_netloc(
        user=parts.username,
        host=parts.hostname,
        port=parts.port,
        password=None,
    )
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def redact_url(url: str) -> str:
    """Return a log-safe ``scheme://user@host:port/dbname`` with no password.

    Query string and fragment are dropped (they may carry ``password=`` or
    other secrets). SQLite URLs are returned with only the password removed
    (they normally have none), because the path is the whole identity there.
    """
    parts = urlsplit(url)
    if parts.scheme.startswith("sqlite"):
        return strip_password(url)
    netloc = _rebuild_netloc(
        user=parts.username,
        host=parts.hostname,
        port=parts.port,
        password=None,
    )
    # Keep only the leading path segment (the dbname); drop query/fragment.
    return urlunsplit((parts.scheme, netloc, parts.path, "", ""))


# ---------------------------------------------------------------------------
# argv builders. No password may appear in the returned lists.
# ---------------------------------------------------------------------------


def build_pg_dump_argv(url: str, kind: BackupKind, out_path: str) -> list[str]:
    """Build the ``pg_dump`` argv for ``kind``.

    Always custom format (``-Fc``), ``--no-owner --no-privileges``, and the
    connection via ``--dbname`` with the password stripped. The password is
    expected in ``PGPASSWORD``/``.pgpass`` and never appears in the argv.
    """
    kind = BackupKind(kind)
    argv = ["pg_dump"]
    if kind is BackupKind.schema:
        argv.append("--schema-only")
    elif kind is BackupKind.data:
        argv.append("--data-only")
    argv += [
        "-Fc",
        "--no-owner",
        "--no-privileges",
        f"--dbname={strip_password(url)}",
        f"--file={out_path}",
    ]
    return argv


def build_pg_restore_argv(
    url: str,
    dump_path: str,
    *,
    create: bool = False,
    clean: bool = False,
) -> list[str]:
    """Build the ``pg_restore`` argv. Password stripped from ``--dbname``."""
    argv = [
        "pg_restore",
        "--no-owner",
        "--no-privileges",
        f"--dbname={strip_password(url)}",
    ]
    if create:
        argv.append("--create")
    if clean:
        argv.append("--clean")
    argv.append(dump_path)
    return argv


# ---------------------------------------------------------------------------
# Checksums & metadata.
# ---------------------------------------------------------------------------


def sha256_file(path: str | Path) -> str:
    """Streaming SHA-256 hex digest of ``path`` (constant memory)."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True)
class BackupMetadata:
    """Sidecar describing one dump file. JSON round-trippable."""

    filename: str
    kind: str
    sha256: str
    size_bytes: int
    db_server_version: str
    schema_revision: str
    created_at: str
    source_environment: str

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "BackupMetadata":
        fields = (
            "filename",
            "kind",
            "sha256",
            "size_bytes",
            "db_server_version",
            "schema_revision",
            "created_at",
            "source_environment",
        )
        return cls(**{name: d[name] for name in fields})


def write_metadata(meta: BackupMetadata, meta_path: str | Path) -> None:
    Path(meta_path).write_text(
        json.dumps(meta.to_dict(), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def read_metadata(meta_path: str | Path) -> BackupMetadata:
    data = json.loads(Path(meta_path).read_text(encoding="utf-8"))
    return BackupMetadata.from_dict(data)


def compute_metadata(
    dump_path: str | Path,
    *,
    kind: BackupKind | str,
    db_server_version: str,
    schema_revision: str,
    source_environment: str,
    created_at: str | None = None,
) -> BackupMetadata:
    """Derive metadata for an existing dump file (checksum + size)."""
    path = Path(dump_path)
    if created_at is None:
        created_at = datetime.now(timezone.utc).isoformat()
    return BackupMetadata(
        filename=path.name,
        kind=str(BackupKind(kind)),
        sha256=sha256_file(path),
        size_bytes=path.stat().st_size,
        db_server_version=db_server_version,
        schema_revision=schema_revision,
        created_at=created_at,
        source_environment=source_environment,
    )


@dataclass(frozen=True)
class VerifyResult:
    ok: bool
    checksum_ok: bool
    metadata_ok: bool
    problems: list[str] = field(default_factory=list)


_REQUIRED_META_FIELDS = (
    "filename",
    "kind",
    "sha256",
    "db_server_version",
    "schema_revision",
    "created_at",
    "source_environment",
)


def verify_backup(dump_path: str | Path, meta_path: str | Path) -> VerifyResult:
    """Verify a dump against its sidecar: checksum, size, and well-formedness.

    ``ok`` is ``checksum_ok and metadata_ok``. All discovered problems are
    aggregated so a caller sees every failure at once rather than the first.
    """
    problems: list[str] = []
    dump = Path(dump_path)
    meta_p = Path(meta_path)

    metadata_ok = True
    meta: BackupMetadata | None = None
    if not meta_p.exists():
        metadata_ok = False
        problems.append(f"metadata file missing: {meta_p}")
    else:
        try:
            meta = read_metadata(meta_p)
        except (KeyError, ValueError, TypeError) as exc:
            metadata_ok = False
            problems.append(f"metadata not well-formed: {exc}")

    if meta is not None:
        for name in _REQUIRED_META_FIELDS:
            value = getattr(meta, name, None)
            if value is None or (isinstance(value, str) and not value.strip()):
                metadata_ok = False
                problems.append(f"metadata field empty: {name}")
        try:
            BackupKind(meta.kind)
        except ValueError:
            metadata_ok = False
            problems.append(f"metadata kind invalid: {meta.kind!r}")

    checksum_ok = True
    if not dump.exists():
        checksum_ok = False
        problems.append(f"dump file missing: {dump}")
    elif meta is not None:
        actual_sha = sha256_file(dump)
        if actual_sha != meta.sha256:
            checksum_ok = False
            problems.append(
                f"checksum mismatch: expected {meta.sha256}, got {actual_sha}"
            )
        actual_size = dump.stat().st_size
        if meta.size_bytes != actual_size:
            checksum_ok = False
            problems.append(
                f"size mismatch: recorded {meta.size_bytes}, actual {actual_size}"
            )
    else:
        # No usable metadata to compare against.
        checksum_ok = False
        problems.append("cannot verify checksum without valid metadata")

    return VerifyResult(
        ok=checksum_ok and metadata_ok,
        checksum_ok=checksum_ok,
        metadata_ok=metadata_ok,
        problems=problems,
    )
