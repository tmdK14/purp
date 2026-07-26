"""``purp-admin login`` -- drives the Task 4 wallet-signature login state
machine end to end via the loopback listener.

Security properties (owner-flagged, BINDING):

* The loopback listener binds ``127.0.0.1`` only, on a random port
  (``loopback.py``).
* ``state`` and the PKCE verifier are generated locally, freshly, per
  attempt (``pkce.py``) and are never logged; only their hash
  (``state``) / derived challenge (PKCE) ever leave this process before the
  final ``exchange`` call.
* The resulting admin bearer token is persisted ONLY via the OS keychain
  (``credentials.py``) unless the caller explicitly requested
  ``one_shot=True``, in which case it is never persisted at all.
"""
from __future__ import annotations

import webbrowser
from typing import Callable

from ..client import AdminClient
from ..credentials import CredentialStore, save_credential
from ..loopback import start_loopback_listener
from ..pkce import generate_pkce, generate_state, hash_state


class LoginFailed(RuntimeError):
    pass


def login(
    *,
    base_url: str,
    callback_path: str,
    principal: str,
    client: AdminClient,
    one_shot: bool = False,
    browser_open: Callable[[str], object] = webbrowser.open,
    print_fn: Callable[[str], None] = print,
) -> tuple[str, CredentialStore]:
    """Run one full login attempt and return ``(token, store)``.

    ``client`` is expected to be unauthenticated (no token yet) and pointed
    at ``base_url``; its ``create_login_request``/``exchange`` methods drive
    the Task 4 state machine.
    """
    server = start_loopback_listener(callback_path)
    try:
        state = generate_state()
        pkce = generate_pkce()

        login_request = client.create_login_request(
            redirect_uri=server.redirect_uri,
            state_hash=hash_state(state),
            pkce_challenge=pkce.challenge,
        )
        request_id = login_request["request_id"]

        approve_url = f"{base_url.rstrip('/')}/admin/login?request_id={request_id}"
        print_fn(f"Open this URL to approve the login (or it will open automatically): {approve_url}")
        browser_open(approve_url)

        print_fn("Waiting for browser approval on the local loopback listener...")
        result = server.wait_for_callback()
    finally:
        server.server_close()

    if result.error or not result.code:
        raise LoginFailed("admin login was not completed (no exchange code received)")

    exchange_response = client.exchange(
        request_id=request_id,
        code=result.code,
        code_verifier=pkce.verifier,
        state=state,
    )
    token = exchange_response.get("admin_token")
    if not token:
        raise LoginFailed("admin login exchange did not return a token")

    store = save_credential(principal, token, one_shot=one_shot)
    print_fn(
        f"Logged in as {principal} "
        f"({'memory-only, not persisted' if one_shot else 'persisted via OS keychain'})."
    )
    return token, store
