"""Durable, signer-only encrypted API-key custody (testnet-only, fail-closed).

Threat model / invariants
--------------------------
* The plaintext Lighter API private key is NEVER written to disk, returned from
  any endpoint, embedded in a log line, or placed in an exception message.
* Only THIS signer service holds the master KEK (a Railway secret,
  ``PURP_SIGNER_MASTER_KEK``) and only THIS service mounts the volume that stores
  the ciphertext (``PURP_SIGNER_CUSTODY_DIR``). No API/worker/frontend can read
  either.
* Every failure mode fails CLOSED: missing volume, missing/short KEK, wrong KEK,
  corrupted ciphertext, or a slot conflict all raise :class:`CustodyError` and
  never fall back to plaintext or a weaker path.

Envelope encryption
--------------------
A fresh 32-byte data-encryption key (DEK) encrypts the private key with
AES-256-GCM. The DEK is then wrapped (encrypted) with the master KEK, also
AES-256-GCM. Both operations bind the slot coordinates as GCM AAD, so a blob can
never be transplanted to a different environment / account / api-key slot or a
different format version without failing authentication.

This two-layer (DEK wrapped by KEK) shape is deliberately KMS-ready: a later,
explicitly-authorized increment can replace :class:`_SoftwareKek` with a KMS
wrap/unwrap call WITHOUT changing the on-disk record shape or any
API/worker-facing contract. Storage is likewise behind the :class:`KeyStore`
interface for the same reason.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

FORMAT_VERSION = 1
STORAGE_BACKEND = "railway-volume-aesgcm-envelope/v1"
KIND = "lighter-api-key"

# Env var names (documented here so the runbook and readiness agree on one place).
ENV_CUSTODY_DIR = "PURP_SIGNER_CUSTODY_DIR"
ENV_MASTER_KEK = "PURP_SIGNER_MASTER_KEK"
ENV_DURABLE_ENABLED = "PURP_SIGNER_DURABLE_CUSTODY"

# The signer is testnet-only; the environment is a fixed, authenticated AAD input.
CUSTODY_ENVIRONMENT = "testnet"

_NONCE_LEN = 12  # 96-bit GCM nonce (recommended)
_KEY_LEN = 32  # AES-256


class CustodyError(Exception):
    """Any fail-closed custody condition. Messages are ALWAYS sanitized (they
    never contain key material, ciphertext, or a KEK)."""


# --------------------------------------------------------------------------- #
# Slot + record model
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class Slot:
    account_index: int
    api_key_index: int
    environment: str = CUSTODY_ENVIRONMENT

    def aad(self) -> bytes:
        """Authenticated additional data binding this record to its slot.

        Any tamper with the plaintext header (env/account/api-key/version) makes
        GCM authentication fail on decrypt, so the ciphertext cannot be moved to
        a different slot or replayed under a different format version."""
        return (
            f"purp-signer-custody|v{FORMAT_VERSION}|{self.environment}"
            f"|acct={self.account_index}|key={self.api_key_index}"
        ).encode("utf-8")

    def filename(self) -> str:
        return (
            f"apikey-{self.environment}-acct{self.account_index}"
            f"-key{self.api_key_index}.v{FORMAT_VERSION}.json"
        )


@dataclass(frozen=True, slots=True)
class PublicKeyMaterial:
    """Non-secret material safe to surface to the (internal) caller."""

    account_index: int
    api_key_index: int
    environment: str
    public_key: str
    fingerprint: str
    created_at_utc: str
    generation: int


# --------------------------------------------------------------------------- #
# KEK abstraction (software today; swappable to KMS later)
# --------------------------------------------------------------------------- #
def _decode_kek(raw: str) -> bytes:
    """Decode the master KEK env value to exactly 32 bytes, else fail closed.

    Accepts 64-char hex, or standard/urlsafe base64 that decodes to 32 bytes.
    """
    value = (raw or "").strip()
    if not value:
        raise CustodyError("master KEK is not configured")
    if len(value) == 64:
        try:
            b = bytes.fromhex(value)
            if len(b) == _KEY_LEN:
                return b
        except ValueError:
            pass
    for decoder in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            b = decoder(value + "=" * (-len(value) % 4))
            if len(b) == _KEY_LEN:
                return b
        except Exception:
            pass
    raise CustodyError("master KEK must decode to exactly 32 bytes (hex or base64)")


def _kek_id(kek: bytes) -> str:
    """Non-secret, domain-separated fingerprint of the KEK (for rotation/mismatch
    detection and readiness). Never the KEK itself."""
    return hashlib.sha256(b"purp-signer-kek-id/v1|" + kek).hexdigest()[:12]


class _SoftwareKek:
    """Wrap/unwrap a DEK with the software master KEK. The KMS variant would
    implement the same two methods against a remote key."""

    __slots__ = ("_aes", "id")

    def __init__(self, kek: bytes) -> None:
        self._aes = AESGCM(kek)
        self.id = _kek_id(kek)

    def wrap(self, dek: bytes, aad: bytes) -> dict[str, str]:
        nonce = os.urandom(_NONCE_LEN)
        ct = self._aes.encrypt(nonce, dek, aad)
        return {"nonce": _b64(nonce), "ciphertext": _b64(ct)}

    def unwrap(self, wrapped: dict[str, Any], aad: bytes) -> bytes:
        try:
            nonce = _unb64(wrapped["nonce"])
            ct = _unb64(wrapped["ciphertext"])
            return self._aes.decrypt(nonce, ct, aad)
        except (InvalidTag, KeyError, ValueError, TypeError) as exc:
            # Wrong KEK or corrupted wrap -> fail closed, sanitized.
            raise CustodyError("cannot unwrap DEK (wrong KEK or corrupted blob)") from exc


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def _unb64(s: Any) -> bytes:
    return base64.b64decode(str(s))


# --------------------------------------------------------------------------- #
# KeyStore interface + status
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class CustodyStatus:
    """Sanitized readiness view — booleans, a backend label, and a NON-secret KEK
    fingerprint only. Never any key/ciphertext material."""

    storage_backend: str
    format_version: int
    volume_present: bool
    kek_present: bool
    kek_id: str | None
    encrypted_key_present: bool
    # Public, non-secret fingerprints of any stored keys (sha256(public_key)[:16]).
    # Empty when no key exists. NEVER a private key, ciphertext, DEK, or KEK.
    key_fingerprints: tuple[str, ...] = ()


class KeyStore(Protocol):
    def status(self) -> CustodyStatus: ...
    def load_public(self, slot: Slot) -> PublicKeyMaterial | None: ...
    def create(self, slot: Slot, *, private_key: str, public_key: str) -> PublicKeyMaterial: ...
    def load_secret(self, slot: Slot) -> str: ...


# --------------------------------------------------------------------------- #
# Volume-backed envelope KeyStore
# --------------------------------------------------------------------------- #
class EnvelopeKeyStore:
    """AES-256-GCM envelope custody on a signer-only volume.

    Construction fails closed when the volume directory is absent or the KEK is
    missing/short. ``load_public``/``load_secret`` fail closed on wrong KEK or any
    corruption. ``create`` is atomic + exclusive: a second create for an existing
    slot raises (no silent overwrite, no second key)."""

    def __init__(self, custody_dir: str | os.PathLike[str], master_kek: str) -> None:
        directory = Path(custody_dir)
        if not directory.is_dir():
            raise CustodyError("custody volume directory is not present")
        self._dir = directory
        self._kek = _SoftwareKek(_decode_kek(master_kek))

    # -- introspection ------------------------------------------------------ #
    def status(self) -> CustodyStatus:
        fingerprints = _read_fingerprints(self._dir)
        return CustodyStatus(
            storage_backend=STORAGE_BACKEND,
            format_version=FORMAT_VERSION,
            volume_present=self._dir.is_dir(),
            kek_present=True,  # constructor already validated the KEK
            kek_id=self._kek.id,
            encrypted_key_present=bool(fingerprints),
            key_fingerprints=fingerprints,
        )

    # -- read --------------------------------------------------------------- #
    def _read_record(self, slot: Slot) -> dict[str, Any] | None:
        path = self._dir / slot.filename()
        if not path.is_file():
            return None
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError) as exc:
            raise CustodyError("custody record is unreadable or corrupted") from exc
        if not isinstance(record, dict):
            raise CustodyError("custody record is malformed")
        # Header must match the slot we resolved the filename from; a mismatch
        # means tampering -> fail closed (also enforced cryptographically via AAD).
        if (
            record.get("format_version") != FORMAT_VERSION
            or record.get("environment") != slot.environment
            or record.get("account_index") != slot.account_index
            or record.get("api_key_index") != slot.api_key_index
        ):
            raise CustodyError("custody record header does not match its slot")
        stored_kek = record.get("kek_id")
        if stored_kek is not None and stored_kek != self._kek.id:
            # A different KEK produced this blob -> fail closed early and clearly.
            raise CustodyError("custody record was sealed under a different KEK")
        return record

    def load_public(self, slot: Slot) -> PublicKeyMaterial | None:
        record = self._read_record(slot)
        if record is None:
            return None
        return _to_public(slot, record)

    def load_secret(self, slot: Slot) -> str:
        """Decrypt and return the plaintext private key for INTERNAL signing use
        only. There is deliberately no endpoint that calls this and returns it."""
        record = self._read_record(slot)
        if record is None:
            raise CustodyError("no custody record for slot")
        aad = slot.aad()
        dek = self._kek.unwrap(record.get("wrapped_dek") or {}, aad)
        try:
            secret_blob = record.get("secret") or {}
            nonce = _unb64(secret_blob["nonce"])
            ct = _unb64(secret_blob["ciphertext"])
            plaintext = AESGCM(dek).decrypt(nonce, ct, aad)
        except (InvalidTag, KeyError, ValueError, TypeError) as exc:
            raise CustodyError("cannot decrypt custody secret (corrupted blob)") from exc
        finally:
            dek = b"\x00" * len(dek)
        return plaintext.decode("utf-8")

    # -- write -------------------------------------------------------------- #
    def create(self, slot: Slot, *, private_key: str, public_key: str) -> PublicKeyMaterial:
        if not private_key or not public_key:
            raise CustodyError("cannot store empty key material")
        aad = slot.aad()
        dek = os.urandom(_KEY_LEN)
        try:
            secret_nonce = os.urandom(_NONCE_LEN)
            secret_ct = AESGCM(dek).encrypt(secret_nonce, private_key.encode("utf-8"), aad)
            wrapped = self._kek.wrap(dek, aad)
        finally:
            dek = b"\x00" * len(dek)

        fingerprint = hashlib.sha256(public_key.encode("utf-8")).hexdigest()[:16]
        created_at = datetime.now(timezone.utc).isoformat()
        record = {
            "format_version": FORMAT_VERSION,
            "kind": KIND,
            "storage_backend": STORAGE_BACKEND,
            "environment": slot.environment,
            "account_index": slot.account_index,
            "api_key_index": slot.api_key_index,
            # Public material (safe to store in the clear).
            "public_key": public_key,
            "fingerprint": fingerprint,
            "created_at_utc": created_at,
            "kek_id": self._kek.id,
            "rotation": {
                "generation": 1,
                "rotated_at_utc": None,
                "previous_fingerprint": None,
            },
            # Envelope: DEK wrapped by the KEK; secret encrypted by the DEK.
            "wrapped_dek": wrapped,
            "secret": {"nonce": _b64(secret_nonce), "ciphertext": _b64(secret_ct)},
        }
        self._atomic_exclusive_write(slot, record)
        return _to_public(slot, record)

    def _atomic_exclusive_write(self, slot: Slot, record: dict[str, Any]) -> None:
        """Write the record atomically and EXCLUSIVELY.

        A staging temp file is fsync'd, then ``os.link``'d to the final path.
        ``link`` fails if the final path already exists -> a second create for an
        already-provisioned slot fails closed with no overwrite. The directory is
        fsync'd so the rename is durable across a crash/restart.
        """
        path = self._dir / slot.filename()
        if path.exists():
            raise CustodyError("slot is already provisioned (refusing to overwrite)")
        data = (json.dumps(record, separators=(",", ":"), sort_keys=True) + "\n").encode("utf-8")

        fd, tmp_name = tempfile.mkstemp(prefix=".tmp-custody-", dir=str(self._dir))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            _chmod_600(tmp_path)
            try:
                os.link(tmp_path, path)  # atomic + exclusive (fails if path exists)
            except FileExistsError as exc:
                raise CustodyError(
                    "slot is already provisioned (refusing to overwrite)"
                ) from exc
        finally:
            try:
                tmp_path.unlink()
            except OSError:
                pass
        _chmod_600(path)
        _fsync_dir(self._dir)


def _to_public(slot: Slot, record: dict[str, Any]) -> PublicKeyMaterial:
    rotation = record.get("rotation") or {}
    return PublicKeyMaterial(
        account_index=slot.account_index,
        api_key_index=slot.api_key_index,
        environment=slot.environment,
        public_key=str(record.get("public_key", "")),
        fingerprint=str(record.get("fingerprint", "")),
        created_at_utc=str(record.get("created_at_utc", "")),
        generation=int(rotation.get("generation", 1)),
    )


def _chmod_600(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except (OSError, NotImplementedError):
        # POSIX permission bits are best-effort (Windows dev boxes ignore them);
        # the real isolation is the signer-only volume + KEK, not the mode bits.
        pass


def _fsync_dir(directory: Path) -> None:
    try:
        dir_fd = os.open(str(directory), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        pass
    finally:
        os.close(dir_fd)


# --------------------------------------------------------------------------- #
# Factory + status helpers (used by the endpoint + readiness probe)
# --------------------------------------------------------------------------- #
def durable_custody_enabled() -> bool:
    return os.environ.get(ENV_DURABLE_ENABLED, "false").strip().lower() == "true"


def build_key_store() -> EnvelopeKeyStore:
    """Construct the volume-backed store from THIS service's env, or fail closed.

    Raises :class:`CustodyError` when the volume or KEK is missing/invalid — the
    caller maps that to a 503 so a mis-provisioned signer never silently degrades.
    """
    custody_dir = os.environ.get(ENV_CUSTODY_DIR, "").strip()
    if not custody_dir:
        raise CustodyError("custody volume directory is not configured")
    master_kek = os.environ.get(ENV_MASTER_KEK, "")
    return EnvelopeKeyStore(custody_dir, master_kek)


def custody_status() -> CustodyStatus:
    """Best-effort sanitized status for the readiness probe (never raises)."""
    custody_dir = os.environ.get(ENV_CUSTODY_DIR, "").strip()
    volume_present = bool(custody_dir) and Path(custody_dir).is_dir()
    kek_present = False
    kek_id: str | None = None
    try:
        kek_present_bytes = _decode_kek(os.environ.get(ENV_MASTER_KEK, ""))
        kek_present = True
        kek_id = _kek_id(kek_present_bytes)
    except CustodyError:
        kek_present = False
    fingerprints: tuple[str, ...] = ()
    if volume_present:
        fingerprints = _read_fingerprints(Path(custody_dir))
    return CustodyStatus(
        storage_backend=STORAGE_BACKEND,
        format_version=FORMAT_VERSION,
        volume_present=volume_present,
        kek_present=kek_present,
        kek_id=kek_id,
        encrypted_key_present=bool(fingerprints),
        key_fingerprints=fingerprints,
    )


# --------------------------------------------------------------------------- #
# Durable replay / idempotency guard (same signer-only volume as key custody)
# --------------------------------------------------------------------------- #
# Sub-directory under the custody volume that holds idempotency markers. Kept
# separate from the key records so a directory scan for keys never sees them and
# vice-versa.
REPLAY_SUBDIR = "idempotency"
# Prune markers older than this. Chosen >= the maximum plausible request expiry
# window (short-lived signing requests) so a still-valid retry always finds its
# marker, while the volume can never grow without bound. 24h is comfortably above
# any request TTL the caller sets.
REPLAY_TTL_SECONDS = 24 * 60 * 60


class DurableReplayGuard:
    """Exactly-once idempotency guard persisted on the signer-only volume.

    Survives a process restart / a second replica: each idempotency key maps to a
    single marker file whose name is the key's SHA-256, created atomically and
    EXCLUSIVELY via the same fsync + ``os.link`` pattern :class:`EnvelopeKeyStore`
    uses. The first writer wins; any concurrent or later attempt for the same key
    observes the existing marker and is rejected (the caller returns 409).

    The stored artifact contains NO order payload, signature, or key material — a
    hashed key + creation timestamp only. Markers older than ``ttl_seconds`` are
    pruned on each reservation so the volume footprint stays bounded.
    """

    __slots__ = ("_dir", "_ttl")

    def __init__(
        self,
        base_dir: str | os.PathLike[str],
        ttl_seconds: int = REPLAY_TTL_SECONDS,
    ) -> None:
        base = Path(base_dir)
        if not base.is_dir():
            raise CustodyError("custody volume directory is not present")
        directory = base / REPLAY_SUBDIR
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise CustodyError("cannot create idempotency directory") from exc
        self._dir = directory
        self._ttl = int(ttl_seconds)

    def _path_for(self, key: str) -> tuple[Path, str]:
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        return self._dir / f"idem-{digest}.json", digest

    def check_and_reserve(self, key: str) -> bool:
        """Reserve ``key`` exactly once.

        Returns ``True`` when this is the FIRST reservation of ``key`` (the marker
        was created now) and ``False`` when a marker already exists (a replay — the
        caller maps this to 409). Concurrency-safe: two simultaneous reservations of
        the same key resolve to exactly one ``True`` via the atomic ``os.link``.
        """
        self._prune()
        path, digest = self._path_for(key)
        if path.exists():
            return False
        record = {
            # A one-way hash of the idempotency key ONLY — never the raw key, the
            # order payload, a signature, or any key material.
            "key_sha256": digest,
            "created_at_utc": datetime.now(timezone.utc).isoformat(),
            "created_at_epoch": int(time.time()),
        }
        data = (
            json.dumps(record, separators=(",", ":"), sort_keys=True) + "\n"
        ).encode("utf-8")
        fd, tmp_name = tempfile.mkstemp(prefix=".tmp-idem-", dir=str(self._dir))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            _chmod_600(tmp_path)
            try:
                os.link(tmp_path, path)  # atomic + exclusive (fails if path exists)
            except FileExistsError:
                # Lost the create race -> another request already reserved this key.
                return False
        finally:
            try:
                tmp_path.unlink()
            except OSError:
                pass
        _fsync_dir(self._dir)
        return True

    def _prune(self) -> None:
        """Delete markers older than the TTL so the volume footprint stays bounded.

        Best-effort and never raises: a marker whose age can't be determined is left
        in place (fail-safe toward KEEPING replay protection). Age is taken from the
        stored epoch when readable, else the file mtime.
        """
        cutoff = time.time() - self._ttl
        try:
            markers = list(self._dir.glob("idem-*.json"))
        except OSError:
            return
        for marker in markers:
            ts = self._marker_epoch(marker)
            if ts is not None and ts < cutoff:
                try:
                    marker.unlink()
                except OSError:
                    pass

    @staticmethod
    def _marker_epoch(marker: Path) -> float | None:
        try:
            rec = json.loads(marker.read_text(encoding="utf-8"))
            if isinstance(rec, dict) and isinstance(rec.get("created_at_epoch"), int):
                return float(rec["created_at_epoch"])
        except (ValueError, OSError):
            pass
        try:
            return marker.stat().st_mtime
        except OSError:
            return None


def build_replay_guard(ttl_seconds: int = REPLAY_TTL_SECONDS) -> DurableReplayGuard:
    """Construct the volume-backed replay guard from THIS service's env, or fail
    closed. Reuses ``PURP_SIGNER_CUSTODY_DIR`` (the SAME signer-only volume custody
    uses — no new env var). Raises :class:`CustodyError` when the volume is absent.
    """
    custody_dir = os.environ.get(ENV_CUSTODY_DIR, "").strip()
    if not custody_dir:
        raise CustodyError("custody volume directory is not configured")
    return DurableReplayGuard(custody_dir, ttl_seconds=ttl_seconds)


def _read_fingerprints(directory: Path) -> tuple[str, ...]:
    """Sorted, sanitized public fingerprints of any stored keys (never raises).

    Reads ONLY the cleartext ``fingerprint`` field (``sha256(public_key)[:16]``)
    from each record — never the ciphertext, wrapped DEK, KEK, or private key.
    """
    out: list[str] = []
    try:
        for path in sorted(directory.glob("apikey-*.json")):
            try:
                rec = json.loads(path.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                continue
            fp = rec.get("fingerprint") if isinstance(rec, dict) else None
            if isinstance(fp, str) and fp:
                out.append(fp)
    except OSError:
        return ()
    return tuple(out)
