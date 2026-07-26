"""``purp-admin logout`` -- deletes the local credential AND revokes the
server-side admin session, always both, in that order-independent sense
that neither is skipped even if the other already succeeded/failed.
"""
from __future__ import annotations

from typing import Callable

from ..client import AdminClient
from ..credentials import CredentialStore, delete_credential


def logout(
    *,
    principal: str,
    client: AdminClient,
    store: CredentialStore | None = None,
    all_sessions: bool = False,
    print_fn: Callable[[str], None] = print,
) -> None:
    """Revoke the server-side admin session and delete the local credential.

    Both steps always run: deleting the local credential never gets skipped
    just because the server call raised, and vice versa -- a partial logout
    (local delete without server revoke, or server revoke without local
    delete) must never be silently left in place.
    """
    server_error: Exception | None = None
    try:
        if all_sessions:
            client.logout_all()
        else:
            client.logout()
    except Exception as exc:  # noqa: BLE001 - re-raised below, after cleanup still runs
        server_error = exc

    if store is not None:
        store.delete(principal)
    else:
        delete_credential(principal)

    print_fn(f"Logged out {principal} (local credential deleted).")

    if server_error is not None:
        raise server_error
