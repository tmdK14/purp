# Plan 6 — Privy ↔ Lighter signature compatibility proof (BLOCKED on official facts)

Privy signs a raw secp256k1 hash, but a Privy signature is NOT automatically
Lighter-acceptable. Before `PrivyLighterSigner` may sign real orders, a
known-answer test must pin every item below from OFFICIAL sources / the real SDK:

canonical Lighter payload · hash algorithm · domain separation · chain/env id ·
account index · subaccount index · nonce · signature byte format · r/s/recovery ·
low-s normalization · expected signer address · current SDK behavior · **whether
Lighter submission accepts an externally-generated signature**.

## Known-answer test (run when PRIVY_* creds + Lighter SDK + official facts exist)
1. Build one canonical testnet order payload.
2. Reference signature via the official Lighter method.
3. Sign the identical hash via Privy.
4. Compare recovered signer + signature encoding.
5. Submit ONLY to Lighter testnet; verify ack + reconciliation.

**STOP condition:** if Lighter requires an SDK flow that cannot accept an
externally-generated Privy signature, stop and report the exact incompatibility.
**Do NOT export the Privy wallet key to work around it.** Until proven, the
production `UnverifiedLighterCodec` fails closed and no order is signed.
