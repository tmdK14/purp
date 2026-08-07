"""Minimal emergency CLI (Plan 3 item 7).

A standalone path to the emergency gateway usable when the main application is
unavailable. It never holds a credential and can only invoke the four allowed
gateway operations. Usage (conceptual):

    python -m app.cli halt --agent AGENT --reason "..." \
        --token $PURP_EMERGENCY_TOKEN --nonce $(uuidgen)

The transport (mTLS to the gateway) is injected; this module builds the request
and prints the sanitized result. It is deliberately tiny and dependency-free.
"""
from __future__ import annotations

import json
import sys
from typing import Callable

from app.gateway import GatewayError, GatewayRequest, OPERATIONS


def build_request(argv: list[str]) -> GatewayRequest:
    if not argv:
        raise GatewayError("INVALID_REQUEST", f"operation required, one of {sorted(OPERATIONS)}")
    op = argv[0]
    kv: dict[str, str] = {}
    it = iter(argv[1:])
    for flag in it:
        if not flag.startswith("--"):
            raise GatewayError("INVALID_REQUEST", f"unexpected argument {flag!r}")
        kv[flag[2:]] = next(it, "")
    return GatewayRequest(
        operation=op, agent_id=kv.get("agent", ""), reason=kv.get("reason", ""),
        auth_token=kv.get("token", ""), nonce=kv.get("nonce", ""),
    )


def main(argv: list[str], *, send: Callable[[GatewayRequest], dict]) -> int:
    try:
        request = build_request(argv)
        result = send(request)
    except GatewayError as exc:
        print(json.dumps({"error": exc.code, "message": str(exc)}))
        return 2
    print(json.dumps({"ok": True, "result": result}))
    return 0


if __name__ == "__main__":  # pragma: no cover - needs a wired transport
    def _unwired(_req):
        raise GatewayError("NO_TRANSPORT", "wire an mTLS gateway transport to use the CLI")

    sys.exit(main(sys.argv[1:], send=_unwired))
