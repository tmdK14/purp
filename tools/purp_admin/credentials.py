"""Human-admin credential storage: OS keychain only, fail closed.

Owner-flagged security gate (BINDING):

* OS credential storage (via the ``keyring`` package) is the ONLY persistent
  mechanism for a human admin's bearer token. There is no plaintext file
  fallback of any kind.
* When the OS credential backend is unavailable (no backend installed,
  headless CI, locked keychain, etc.), persistent ``login`` FAILS CLOSED --
  it raises :class:`CredentialStoreUnavailable` with a clear message rather
  than silently degrading to disk storage.
* A caller that explicitly opts into ``--one-shot`` (memory-only) mode never
  touches the OS keychain and never touches disk: the token lives only in
  the current process's memory (:class:`MemoryCredentialStore`) and is gone
  the moment the process exits.
* Machine tokens (``X-Admin-Token``, env/CI-provided) are NEVER written into
  this human-admin credential store -- see ``client.py``, which reads the
  machine token straight from the environment and never calls
  ``save_credential``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

SERVICE_NAME = "purp-admin"


class CredentialStoreUnavailable(RuntimeError):
    """Raised when persistent (OS-keychain) credential storage cannot be used.

    There is deliberately no plaintext fallback: callers must either fix the
    keychain backend or explicitly opt into one-shot memory-only mode
    (:class:`MemoryCredentialStore`).
    """


def _keyring_backend():
    """Import ``keyring`` lazily so a missing/broken backend fails closed
    with :class:`CredentialStoreUnavailable`, not an unrelated ImportError
    surfacing from deep inside this module at import time.
    """
    try:
        import keyring  # type: ignore
    except Exception as exc:  # pragma: no cover - environment dependent
        raise CredentialStoreUnavailable(
            "the 'keyring' package is not available; persistent admin login "
            "requires an OS credential backend -- use --one-shot for a "
            "memory-only session instead"
        ) from exc
    return keyring


class CredentialStore(Protocol):
    """The minimal interface both the OS-keychain store and the one-shot
    memory-only store implement, so command code never has to branch on
    which one it was handed.
    """

    def save(self, principal: str, token: str) -> None: ...

    def load(self, principal: str) -> str | None: ...

    def delete(self, principal: str) -> None: ...

    def is_persistent(self) -> bool: ...


class KeychainCredentialStore:
    """Persists the human-admin bearer token via the OS keychain, and ONLY
    the OS keychain. Never writes a plaintext file; on any keychain backend
    failure, every operation fails closed by raising
    :class:`CredentialStoreUnavailable` rather than falling back to disk.
    """

    def is_persistent(self) -> bool:
        return True

    def save(self, principal: str, token: str) -> None:
        keyring = _keyring_backend()
        try:
            keyring.set_password(SERVICE_NAME, principal, token)
        except Exception as exc:
            raise CredentialStoreUnavailable(
                "OS credential storage is unavailable; refusing to persist "
                "the admin session (no plaintext fallback exists) -- use "
                "--one-shot for a memory-only session instead"
            ) from exc

    def load(self, principal: str) -> str | None:
        keyring = _keyring_backend()
        try:
            return keyring.get_password(SERVICE_NAME, principal)
        except Exception as exc:
            raise CredentialStoreUnavailable(
                "OS credential storage is unavailable; cannot read the "
                "persisted admin session"
            ) from exc

    def delete(self, principal: str) -> None:
        keyring = _keyring_backend()
        try:
            keyring.delete_password(SERVICE_NAME, principal)
        except Exception:
            # "Nothing stored" (or an already-locked/absent backend on
            # logout) must never block logout from also revoking the
            # server-side session -- deleting an already-absent credential
            # is a no-op, not an error.
            return


@dataclass
class MemoryCredentialStore:
    """Explicit one-shot mode: the token lives only in this process's
    memory. Never calls into ``keyring`` and never writes to disk -- chosen
    by the caller (``--one-shot`` / an equivalent env var), never a silent
    fallback from a failed keychain.
    """

    _tokens: dict[str, str] = field(default_factory=dict)

    def is_persistent(self) -> bool:
        return False

    def save(self, principal: str, token: str) -> None:
        self._tokens[principal] = token

    def load(self, principal: str) -> str | None:
        return self._tokens.get(principal)

    def delete(self, principal: str) -> None:
        self._tokens.pop(principal, None)


def save_credential(principal: str, token: str, *, one_shot: bool = False, store: CredentialStore | None = None) -> CredentialStore:
    """Persist ``token`` for ``principal`` and return the store used.

    ``one_shot=True`` never touches the OS keychain or disk. Otherwise the
    OS keychain is the only persistent mechanism; if it is unavailable this
    raises :class:`CredentialStoreUnavailable` (fail closed -- never a
    plaintext fallback).
    """
    if store is None:
        store = MemoryCredentialStore() if one_shot else KeychainCredentialStore()
    store.save(principal, token)
    return store


def delete_credential(principal: str, *, store: CredentialStore | None = None) -> None:
    """Delete the locally stored credential for ``principal``.

    Used by ``logout`` alongside the server-side session revocation -- see
    ``commands/logout.py``. A missing/never-persisted credential is a no-op.
    """
    if store is None:
        store = KeychainCredentialStore()
    store.delete(principal)
