"""Redis-backed fixed-window limits with a safe single-process fallback."""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from .errors import ErrorCode, V1Error

# `observability.metrics` is imported lazily where used (inside
# `_raise_if_limited`) rather than at module level: this module is imported
# by `runtime_auth.py`, and `observability.metrics` transitively imports
# `risk.rules` -> `risk.context` -> `runtime_auth` -- a module-level import
# here would form an import cycle.


# D4 bounded `scope` label values for `purp_rate_limit_rejections_total`. Any
# limiter key prefix outside this set collapses to "other" so a new call site
# can never introduce an unbounded label value before it is triaged here.
_RATE_LIMIT_SCOPES: frozenset[str] = frozenset(
    {"runtime_preauth", "runtime_credential", "mutation", "admin_login", "other"}
)

_KEY_PREFIX_SCOPES = {
    "preauth": "runtime_preauth",
    "credential": "runtime_credential",
    "admin-approve": "admin_login",
}


def _scope_for_key(key: str) -> str:
    prefix = key.split(":", 1)[0]
    scope = _KEY_PREFIX_SCOPES.get(prefix, "other")
    return scope if scope in _RATE_LIMIT_SCOPES else "other"


_REDIS_FIXED_WINDOW_HIT = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return count
"""
_MAX_LOCAL_KEYS = 10_000


def client_ip_of(request: Any) -> str:
    """Resolve the caller's IP using one convention for every limiter.

    Behind a proxy, `request.client.host` is the proxy for every caller, which
    would collapse a per-IP budget into a single global one. Forwarded headers
    are only meaningful when the deployment terminates behind a trusted proxy;
    document that assumption at the edge rather than trusting them blindly.
    """
    forwarded = (
        request.headers.get("cf-connecting-ip")
        or request.headers.get("x-forwarded-for", "")
    )
    direct = request.client.host if request.client else "unknown"
    return forwarded.split(",", 1)[0].strip() or direct


class RuntimeRateLimiter:
    def __init__(
        self,
        redis_url: str,
        require_redis: bool,
        *,
        redis_factory: Callable[[str], Any] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.redis_url = redis_url.strip()
        self.require_redis = require_redis
        self._redis_factory = redis_factory or self._default_redis_factory
        self._clock = clock
        self._redis: Any | None = None
        self._local: dict[tuple[str, int, int], int] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _default_redis_factory(url: str) -> Any:
        from redis import Redis

        return Redis.from_url(
            url,
            decode_responses=True,
            socket_connect_timeout=0.5,
            socket_timeout=0.5,
        )

    @property
    def distributed(self) -> bool:
        return self._redis is not None

    def startup(self) -> None:
        """Connect once at startup; fail closed only when distributed mode is required."""
        if not self.redis_url:
            if self.require_redis:
                raise RuntimeError("Runtime Redis is required but no URL is configured")
            return
        try:
            candidate = self._redis_factory(self.redis_url)
            candidate.ping()
        except Exception as exc:  # noqa: BLE001 - drivers expose different error types
            self._redis = None
            if self.require_redis:
                raise RuntimeError("Runtime Redis is required but unavailable") from exc
            return
        self._redis = candidate

    def hit(self, key: str, *, limit: int, window_seconds: int) -> None:
        if limit <= 0 or window_seconds <= 0:
            raise ValueError("rate-limit values must be positive")
        now = self._clock()
        window = int(now // window_seconds)
        redis_key = f"purp:runtime:rate:{key}:{window_seconds}:{window}"
        if self._redis is not None:
            try:
                count = int(
                    self._redis.eval(
                        _REDIS_FIXED_WINDOW_HIT,
                        1,
                        redis_key,
                        window_seconds + 1,
                    )
                )
            except Exception as exc:  # noqa: BLE001
                if self.require_redis:
                    raise V1Error(
                        503,
                        ErrorCode.DEPLOYMENT_UNAVAILABLE,
                        "Distributed rate limiting is unavailable",
                    ) from exc
                self._redis = None
            else:
                self._raise_if_limited(count, limit, window_seconds, now, key=key)
                return

        local_key = (key, window_seconds, window)
        with self._lock:
            if local_key not in self._local and len(self._local) >= _MAX_LOCAL_KEYS:
                self._local = {
                    item_key: item_count
                    for item_key, item_count in self._local.items()
                    if (item_key[2] + 1) * item_key[1] > now
                }
                if len(self._local) >= _MAX_LOCAL_KEYS:
                    self._raise_if_limited(limit + 1, limit, window_seconds, now, key=key)
            count = self._local.get(local_key, 0) + 1
            self._local[local_key] = count
        self._raise_if_limited(count, limit, window_seconds, now, key=key)

    @staticmethod
    def _raise_if_limited(
        count: int, limit: int, window_seconds: int, now: float, *, key: str
    ) -> None:
        if count <= limit:
            return
        from .observability.metrics import RATE_LIMIT_REJECTIONS_TOTAL

        RATE_LIMIT_REJECTIONS_TOTAL.labels(scope=_scope_for_key(key)).inc()
        retry_after = window_seconds - int(now % window_seconds)
        raise V1Error(
            429,
            ErrorCode.RATE_LIMITED,
            "Rate limit exceeded",
            {"retry_after_seconds": max(1, retry_after)},
        )
