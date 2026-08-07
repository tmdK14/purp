"""Stateless verification of Privy access & identity tokens (ES256 only).

Local and network-free. The Task 0 verification-key spike proved the Privy key is
ES256 / P-256 and established the exact claim/role rules enforced here
(apps/api/docs/privy-spike-report.md):

    Access token   -> require a non-empty `sid`; reject `linked_accounts`.
    Identity token -> require `linked_accounts`; do NOT require `sid`; tolerate
                      documented extras (e.g. `cr`); enforce `iat` freshness.
    Both           -> ES256 only; valid signature; `iss == privy.io`;
                      `aud == PURP_PRIVY_APP_ID`; valid `exp`; valid `iat` (with a
                      named clock-skew allowance); non-empty string `sub`.

Security: every failure raises `PrivyAuthError`, whose message is always generic
and whose `reason` is one of a FIXED set of sanitized codes. No token, verification
key, DID/`sub`, `sid`, wallet address, or raw PyJWT exception text is ever stored on
the exception or logged. The PyJWT exception chain is suppressed (`from None`).
"""
from __future__ import annotations

import json
import re
import time

import jwt

from ..config import settings

_ISSUER = "privy.io"
_ALGORITHMS = ["ES256"]              # exact allow-list; no alg downgrade / `none`
_CLOCK_SKEW_SECONDS = 30             # named allowance applied to exp and iat
_EVM_ADDRESS_RE = re.compile(r"^0x[0-9a-f]{40}$")

# Fixed, sanitized reason codes. Safe to expose: constant, no dynamic/secret data.
REASON_INVALID_TOKEN = "invalid_token"                      # sig/alg/iss/aud/exp/iat/decode
REASON_INVALID_SUB = "invalid_sub"                          # missing/empty/non-string sub
REASON_ACCESS_ROLE = "access_token_role_violation"         # access token carries linked_accounts
REASON_ACCESS_MISSING_SID = "access_token_missing_sid"     # access token lacks non-empty sid
REASON_IDENTITY_ROLE = "identity_token_role_violation"     # identity token lacks linked_accounts
REASON_IDENTITY_STALE = "identity_token_stale"             # iat older than max age
REASON_LINKED_ACCOUNTS = "linked_accounts_malformed"       # not str/JSON/array/object-entries

_ALLOWED_REASONS = frozenset({
    REASON_INVALID_TOKEN, REASON_INVALID_SUB, REASON_ACCESS_ROLE,
    REASON_ACCESS_MISSING_SID, REASON_IDENTITY_ROLE, REASON_IDENTITY_STALE,
    REASON_LINKED_ACCOUNTS,
})


class PrivyAuthError(Exception):
    """Generic Privy verification failure.

    The message is always the same generic string. `reason` is one of a FIXED set
    of sanitized codes (`_ALLOWED_REASONS`). This exception NEVER carries a token,
    verification key, DID, sid, wallet address, or raw PyJWT text.
    """

    _GENERIC_MESSAGE = "privy token verification failed"

    def __init__(self, reason: str):
        # Defensive: only ever store a known fixed code.
        self.reason = reason if reason in _ALLOWED_REASONS else REASON_INVALID_TOKEN
        super().__init__(self._GENERIC_MESSAGE)


def _decode(token: str) -> dict:
    """Verify signature + shared claims (ES256 only) and return the claims.

    Raises `PrivyAuthError` with a sanitized code; the raw PyJWT exception (which
    could in theory echo input) is suppressed via `from None`.
    """
    if not isinstance(token, str) or not token:
        raise PrivyAuthError(REASON_INVALID_TOKEN)
    try:
        claims = jwt.decode(
            token,
            settings.privy_verification_key.get_secret_value(),
            algorithms=_ALGORITHMS,
            audience=settings.privy_app_id,
            issuer=_ISSUER,
            leeway=_CLOCK_SKEW_SECONDS,
            options={"require": ["exp", "iat", "sub", "aud", "iss"]},
        )
    except Exception:  # noqa: BLE001 - deliberately sanitize; never surface PyJWT text
        raise PrivyAuthError(REASON_INVALID_TOKEN) from None
    # PyJWT validates exp and iat presence/type, but does not reject a FUTURE iat;
    # enforce it here with the same named clock-skew allowance.
    iat = claims.get("iat")
    if not isinstance(iat, (int, float)) or int(iat) > int(time.time()) + _CLOCK_SKEW_SECONDS:
        raise PrivyAuthError(REASON_INVALID_TOKEN)
    sub = claims.get("sub")
    if not isinstance(sub, str) or not sub:
        raise PrivyAuthError(REASON_INVALID_SUB)
    return claims


def verify_access_token(token: str) -> dict:
    """Verify a Privy ACCESS token.

    Requires a non-empty string `sid`; rejects any token carrying `linked_accounts`
    (that is an identity token -> identity-as-access fails).
    """
    claims = _decode(token)
    if "linked_accounts" in claims:
        raise PrivyAuthError(REASON_ACCESS_ROLE)
    sid = claims.get("sid")
    if not isinstance(sid, str) or not sid:
        raise PrivyAuthError(REASON_ACCESS_MISSING_SID)
    return claims


def verify_identity_token(token: str) -> dict:
    """Verify a Privy IDENTITY token.

    Requires `linked_accounts` (access-as-identity fails); does NOT require `sid`;
    tolerates additional verified claims (e.g. `cr`); enforces `iat` freshness
    against `settings.privy_identity_max_age_seconds`.
    """
    claims = _decode(token)
    if "linked_accounts" not in claims:
        raise PrivyAuthError(REASON_IDENTITY_ROLE)
    iat = int(claims["iat"])  # presence/type already validated by _decode
    if (int(time.time()) - iat) > settings.privy_identity_max_age_seconds + _CLOCK_SKEW_SECONDS:
        raise PrivyAuthError(REASON_IDENTITY_STALE)
    return claims


def ethereum_linked_wallets(identity_claims: dict) -> set[str]:
    """Extract normalized-lowercase Ethereum linked wallets from a VERIFIED identity
    token's claims.

    `linked_accounts` is parsed ONLY here (post-verification) and must be: a string,
    valid JSON, an array, with object entries only -- otherwise `PrivyAuthError`
    (`linked_accounts_malformed`).

    Fail-closed contract: an entry that CLAIMS to be an Ethereum wallet
    (`type == "wallet"` and snake_case `chain_type == "ethereum"`) MUST carry a
    valid normalized EVM `address`. A missing, non-string, or malformed address
    raises `PrivyAuthError("linked_accounts_malformed")` -- it is NEVER silently
    skipped, so malformed identity data cannot masquerade as a valid token that
    merely lacks that wallet. Email / Solana / other non-Ethereum entries are
    ignored. The exception stays generic and carries no address / account data.
    """
    raw = identity_claims.get("linked_accounts")
    if not isinstance(raw, str):
        raise PrivyAuthError(REASON_LINKED_ACCOUNTS)          # must be a string
    try:
        accounts = json.loads(raw)
    except (TypeError, ValueError):
        raise PrivyAuthError(REASON_LINKED_ACCOUNTS) from None  # must be valid JSON
    if not isinstance(accounts, list):
        raise PrivyAuthError(REASON_LINKED_ACCOUNTS)          # must be an array
    out: set[str] = set()
    for entry in accounts:
        if not isinstance(entry, dict):
            raise PrivyAuthError(REASON_LINKED_ACCOUNTS)      # object entries only
        if entry.get("type") == "wallet" and entry.get("chain_type") == "ethereum":
            address = entry.get("address")
            if not isinstance(address, str):
                raise PrivyAuthError(REASON_LINKED_ACCOUNTS)  # missing / non-string -> fail closed
            normalized = address.strip().lower()
            if not _EVM_ADDRESS_RE.match(normalized):
                raise PrivyAuthError(REASON_LINKED_ACCOUNTS)  # malformed EVM address -> fail closed
            out.add(normalized)
        # valid email / Solana / other non-Ethereum entries are ignored
    return out
