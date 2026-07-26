"""``purp-admin`` -- internal CLI for the Phase 6 WS2 admin-controls surface.

Owner-flagged security gate (see ``tools/purp_admin/credentials.py`` and
``tools/purp_admin/loopback.py``): this package never prints secrets, never
stores plaintext tokens, binds its loopback login listener to ``127.0.0.1``
only, and refuses to act against production without an explicit,
user-supplied authorization flag.

This is an internal operator tool. It is not part of the public SDK
(``purp-agent-kit``) and is not published.
"""
from __future__ import annotations

__version__ = "0.1.0"
