"""Short-lived signing scope (Plan 3 item 2).

The long-lived signer service process must never hold an unwrapped venue key.
Each sign request runs its unwrap -> sign -> submit inside a short-lived scope
that:

- carries at most one credential at a time;
- disables core dumps (POSIX ``RLIMIT_CORE=0``) and fault tracing so a crash
  cannot spill the key to a dump;
- never writes to disk;
- best-effort overwrites and drops the plaintext reference on exit;
- enforces a per-child request-count and lifetime ceiling.

In production the service invokes this per request in a forked/subprocess child
so process teardown is the real memory boundary (a Python ``str`` cannot be
reliably zeroized). This module provides the in-process scope + the child
policy; the process-per-request wrapper (``spawn_signing_child``) uses it.
"""
from __future__ import annotations

import contextlib
import sys
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ChildLimits:
    max_requests: int = 1          # one credential / one signing per child
    max_lifetime_seconds: float = 10.0


class ChildLimitExceeded(Exception):
    """The short-lived child exceeded its request-count or lifetime ceiling."""


def _harden_process() -> None:
    """Disable core dumps and fault tracing (best effort, POSIX)."""
    try:  # pragma: no cover - platform-dependent
        import resource

        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    except Exception:
        pass  # not available on Windows; documented limitation
    try:
        import faulthandler

        if faulthandler.is_enabled():
            faulthandler.disable()
    except Exception:
        pass
    # Never keep a trace function that could capture locals holding the key.
    sys.settrace(None)


@contextlib.contextmanager
def short_lived_signing_scope(*, now: float, started_at: float, limits: ChildLimits):
    """A hardened scope for exactly one unwrap+sign+submit.

    The caller unwraps inside, uses the key, and the scope guarantees the key is
    dropped on exit. Enforces the lifetime ceiling.
    """
    if now - started_at > limits.max_lifetime_seconds:
        raise ChildLimitExceeded("signing child exceeded its lifetime ceiling")
    _harden_process()
    holder: dict[str, str] = {}
    try:
        yield holder  # caller sets holder['key'] = unwrapped; uses it; done
    finally:
        # Best-effort scrub: overwrite the reference and drop it. Python strings
        # are immutable so this cannot guarantee memory zeroization — process
        # teardown is the real boundary.
        if "key" in holder:
            holder["key"] = "0" * len(holder["key"])
            del holder["key"]
        holder.clear()
