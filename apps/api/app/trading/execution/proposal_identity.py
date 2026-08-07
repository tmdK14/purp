"""Deterministic proposal identity: proposal_id, client_order_id, idempotency.

Plan 7, Phase 3A. Proposal creation must be *deterministic* from the tuple
(agent, strategy version, strategy run, market snapshot, normalized order
intent) so that:

* creating the same logical proposal twice yields the same ``proposal_id`` and
  the same ``client_order_id`` (stable across retries);
* two genuinely different proposals never collide;
* the frontend can never invent a proposal id — the server derives it.

The ``client_order_id`` produced here is an *internal, environment/agent/
strategy-run/proposal-scoped* dedup identifier. It is distinct from the venue's
numeric ``client_order_index`` (a uint48 allocated monotonically at submission
time by :mod:`app.trading.execution.client_order_index`); nothing here is sent
to a venue and nothing here signs anything. No secret material is ever mixed
into an id.

Hashing is BLAKE2b over a canonical JSON encoding (sorted keys, Decimals and
timestamps stringified) so ids are stable across processes and Python's hash
randomization. Only stdlib is used; no floating-point value appears anywhere.
"""
from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from decimal import Decimal
from hashlib import blake2b

__all__ = [
    "CanonicalProposalInputs",
    "canonical_proposal_dict",
    "compute_proposal_id",
    "compute_client_order_id",
    "canonical_payload_hash",
    "idempotency_key_fingerprint",
    "validate_client_order_id",
    "InvalidClientOrderId",
    "CLIENT_ORDER_ID_MAX_LEN",
    "ENVIRONMENTS",
]

# Bound the internal client_order_id well under any venue string limit and keep
# it fixed-shape so a parser/validator is trivial and collisions are impossible
# within the derived space.
CLIENT_ORDER_ID_MAX_LEN = 64
ENVIRONMENTS: frozenset[str] = frozenset({"testnet", "mainnet"})
_ENV_CODE: dict[str, str] = {"testnet": "t", "mainnet": "m"}


class InvalidClientOrderId(ValueError):
    """The client_order_id is not in the deterministic Phase 3A format."""


def _b32(data: bytes) -> str:
    """Lowercase, unpadded RFC4648 base32 of ``data`` (id-safe, no secrets)."""
    return base64.b32encode(data).decode("ascii").rstrip("=").lower()


def _canonical_json(payload: object) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


@dataclass(frozen=True, slots=True)
class CanonicalProposalInputs:
    """The exact, order-independent inputs a proposal is derived from.

    ``strategy_run_id`` and ``market_snapshot_id`` may be ``None`` in Phase 3A
    (populated by Phase 3B/3C); a distinct run/snapshot always yields a distinct
    proposal, and two proposals with identical inputs are the same logical
    proposal.
    """

    environment: str
    agent_id: int
    strategy_version_id: int
    strategy_run_id: str | None
    market_snapshot_id: str | None
    market_id: int
    side: str
    order_type: str
    time_in_force: str
    reduce_only: bool
    quantity: Decimal
    price: Decimal | None
    stop_price: Decimal | None
    take_profit_price: Decimal | None

    def __post_init__(self) -> None:
        if self.environment not in ENVIRONMENTS:
            raise ValueError(f"environment must be one of {sorted(ENVIRONMENTS)}")
        for name in ("quantity", "price", "stop_price", "take_profit_price"):
            value = getattr(self, name)
            if isinstance(value, float):
                raise TypeError(
                    f"CanonicalProposalInputs.{name} must be Decimal, not float; "
                    "financial values must never be floats"
                )


def canonical_proposal_dict(inputs: CanonicalProposalInputs) -> dict:
    """The deterministic, JSON-safe dict a proposal's identity is derived from."""
    return {
        "environment": inputs.environment,
        "agent_id": inputs.agent_id,
        "strategy_version_id": inputs.strategy_version_id,
        "strategy_run_id": inputs.strategy_run_id or "",
        "market_snapshot_id": inputs.market_snapshot_id or "",
        "market_id": inputs.market_id,
        "side": inputs.side,
        "order_type": inputs.order_type,
        "time_in_force": inputs.time_in_force,
        "reduce_only": bool(inputs.reduce_only),
        "quantity": str(inputs.quantity),
        "price": "" if inputs.price is None else str(inputs.price),
        "stop_price": "" if inputs.stop_price is None else str(inputs.stop_price),
        "take_profit_price": (
            "" if inputs.take_profit_price is None else str(inputs.take_profit_price)
        ),
    }


def _digest(inputs: CanonicalProposalInputs, *, size: int) -> bytes:
    text = _canonical_json(canonical_proposal_dict(inputs))
    return blake2b(text.encode("utf-8"), digest_size=size).digest()


def compute_proposal_id(inputs: CanonicalProposalInputs) -> str:
    """Deterministic proposal id: ``prop_`` + 128-bit BLAKE2b, base32.

    Same inputs -> same id (idempotent creation); different inputs -> different
    id with negligible collision probability.
    """
    return "prop_" + _b32(_digest(inputs, size=16))


def compute_client_order_id(inputs: CanonicalProposalInputs) -> str:
    """Environment/agent/strategy-run/proposal-scoped deterministic id.

    Shape: ``p7-<env>-a<agent_id>-r<run8>-<core>`` where ``run8`` scopes the
    strategy run and ``core`` is derived from the full canonical inputs (so it is
    unique per logical proposal and stable across retries). No secret material.
    Bounded to :data:`CLIENT_ORDER_ID_MAX_LEN`.
    """
    env_code = _ENV_CODE[inputs.environment]
    run_seed = (inputs.strategy_run_id or "").encode("utf-8")
    run8 = _b32(blake2b(run_seed, digest_size=5).digest())  # 8 chars
    core = _b32(_digest(inputs, size=15))  # 24 chars
    coid = f"p7-{env_code}-a{inputs.agent_id}-r{run8}-{core}"
    if len(coid) > CLIENT_ORDER_ID_MAX_LEN:  # pragma: no cover - agent_id bound
        # Defensive: an absurdly large agent_id could overflow; hash it too.
        aid = _b32(blake2b(str(inputs.agent_id).encode(), digest_size=5).digest())
        coid = f"p7-{env_code}-a{aid}-r{run8}-{core}"
    return coid


def canonical_payload_hash(payload: object) -> str:
    """Content hash of a request payload (sorted keys, Decimals/timestamps str).

    Used to reject a reused idempotency key that carries a *different* payload.
    """
    return blake2b(_canonical_json(payload).encode("utf-8"), digest_size=32).hexdigest()


def idempotency_key_fingerprint(key: str) -> str:
    """A short, non-reversible fingerprint of an idempotency key for audit.

    The raw idempotency key is never written to an audit trail; this 64-bit
    BLAKE2b fingerprint lets two events be correlated without exposing the key.
    """
    return blake2b(key.encode("utf-8"), digest_size=8).hexdigest()


def validate_client_order_id(coid: str) -> str:
    """Validate the deterministic client_order_id format; return it unchanged.

    Raises :class:`InvalidClientOrderId` if the shape/length/charset is wrong.
    """
    if not coid or len(coid) > CLIENT_ORDER_ID_MAX_LEN:
        raise InvalidClientOrderId(f"length must be 1..{CLIENT_ORDER_ID_MAX_LEN}")
    parts = coid.split("-")
    if len(parts) != 5 or parts[0] != "p7":
        raise InvalidClientOrderId("expected p7-<env>-a<agent>-r<run>-<core>")
    env, agent, run, core = parts[1], parts[2], parts[3], parts[4]
    if env not in _ENV_CODE.values():
        raise InvalidClientOrderId("unknown environment code")
    if not (agent.startswith("a") and len(agent) > 1):
        raise InvalidClientOrderId("malformed agent segment")
    if not (run.startswith("r") and len(run) > 1):
        raise InvalidClientOrderId("malformed run segment")
    allowed = set("abcdefghijklmnopqrstuvwxyz234567")
    if not core or not set(core) <= allowed:
        raise InvalidClientOrderId("malformed core segment")
    return coid
