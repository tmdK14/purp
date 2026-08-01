# Plan 5 — Multi-Wallet Identity (backend record)

The prior model was one `User` row per wallet. Plan 5 adds an authoritative,
explicit user↔wallet binding model matching the approved identity requirements.

## Tables
- `user_wallet_bindings` (`app/v1/models.py::UserWalletBinding`): `user_id`,
  `wallet_address`, `is_primary`, `status` (ACTIVE/REMOVED), `binding_version`,
  `verified_at`. Constraints: partial-unique `uq_wallet_binding_active`
  (a wallet is ACTIVE for at most one user — silent reassignment impossible),
  partial-unique `uq_wallet_binding_primary` (one primary per user), status CHECK.
- Migration **`live11walletbind01`** with a reviewed backfill: each existing
  `users` row becomes its own ACTIVE primary binding (uniquely provable 1:1).
  Up/down/re-up clean; single head.

## Services (`app/services/wallet_binding.py`)
- `resolve_user_id_for_wallet` — any verified wallet resolves its authoritative
  user (used by the live-API dependency, so agent ownership is preserved across a
  user's wallets).
- `ensure_primary_identity` — first sign-in creates the User + ACTIVE primary
  binding; never rebinds a wallet already bound to another user.
- `add_wallet` — attaches a verified wallet; rejects a wallet ACTIVE-bound to a
  different user (`WALLET_MISMATCH`); idempotent for the same user.
- `list_wallets`, `remove_wallet` — the last ACTIVE wallet cannot be removed
  (`LAST_WALLET`); the primary is never removed automatically (`PRIMARY_WALLET`);
  the primary never changes automatically.

## Auth wiring (`app/services/auth.py`)
- `verify_signature` (action `sign-in`) now resolves/creates identity via
  `ensure_primary_identity` and mints the session.
- `verify_add_wallet` — verifies a **fresh signature from the new wallet** on an
  `action='add-wallet'` challenge bound to the current session; attaches the
  binding; never mints a session; audits `auth.add_wallet`.
- `app/v1/live/dependencies.resolve_user_id` resolves via the binding model.

## Routes (`/auth/wallets`)
- `POST /auth/wallets/nonce` — issue an add-wallet challenge for a NEW wallet
  (requires the current authenticated session).
- `POST /auth/wallets/verify` — verify the new wallet's fresh signature + attach.
- `GET /auth/wallets` — list the current user's ACTIVE wallets.
- `POST /auth/wallets/remove` — explicit, audited removal.

## Tests (`app/tests/test_wallet_binding.py`, 9)
first sign-in creates primary; second sign-in same wallet → same user; add-wallet
attaches + both wallets resolve the same user (ownership preserved); wallet bound
to another user cannot be reassigned (`WALLET_MISMATCH`); DB blocks two ACTIVE
bindings for one wallet; cannot remove the last wallet; cannot remove the primary
and the primary does not auto-change; add-wallet requires a fresh signature from
the new wallet; a `sign-in` challenge cannot be used to add a wallet.

OpenAPI + `packages/purp-client` regenerated (4 new `/auth/wallets` paths),
drift-free, `tsc` clean.
