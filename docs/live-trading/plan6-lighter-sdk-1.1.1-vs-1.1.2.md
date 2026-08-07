# Lighter SDK 1.1.1 vs 1.1.2 — comparison (offline, reproducible)

Date 2026-08-03. Both tested offline on Python 3.14; 1.1.1 is the pinned evidence
baseline (`apps/api/.venv`), 1.1.2 in a throwaway venv. **No runtime upgrade performed.**

| Item | 1.1.1 (pinned) | 1.1.2 |
|---|---|---|
| Wheel SHA-256 | `dcd63f7ed976cba7fe0e07394c4c600a433eb3a9033e5166523bae37f4ce455a` | `3e24211acd06081001e39dece2fa1f10e69405908272a51ce5d70f284175b5a0` |
| win DLL SHA-256 | `e36c6df7…cad35b` | `6e5ede71…4299b66` (rebuilt; same 18,341,044 B) |
| linux-amd64.so SHA-256 | `94d93358…1cc1ad` | `e18ff6ba…41963f9` (changed) |
| API key priv/pub length | 40 / 40 bytes | 40 / 40 bytes |
| create-order (valid GTT) | tx_type 14, Sig 80 B, no L1Sig | identical |
| cancel-order | tx_type 15, Sig 80 B | identical |
| withdraw | tx_type 13, Sig 80 B, **no L1Sig (API key alone)** | identical |
| ORDER_TYPE_LIMIT / IOC / 28d expiry / default apikey idx | 0 / 0 / -1 / 255 | same |
| **chain_id for `api.rh-testnet.lighter.xyz`** | **304 (WRONG — mainnet)** | **300 (correct testnet)** |
| chain_id logic | `304 if ("mainnet" in url or "api" in url) else 300` (the `"api"` substring wrongly forces 304) | host-specific: `mainnet.zklighter→304`, `testnet.zklighter→300`, `api.rh.lighter→466324`, `api.rh-testnet.lighter→300`, else 304; plus optional `chain_id=` ctor override |
| SignCreateOrder takes chain_id? | No (only via CreateClient) | No (same C ABI) |
| Method diff | has `get_api_key_nonce` | `get_api_key_nonce` **removed**; nonce manager rewritten (async locks) |
| Py 3.14 import/construct | works (ctor needs running loop) | works |

## Key takeaways
- **1.1.1 derives the WRONG signing chain_id for the Robinhood testnet URL (304 = mainnet).**
  1.1.2 fixes this to 300 and adds an explicit `chain_id` override. Confirms item 3: the
  Lighter signing-domain ids (`300`/`304`/`466324`) are a **separate layer** from the EVM
  chain id (`46630`/`4663`).
- Order/cancel/withdraw all sign with the **API key alone** (80-byte L2 Sig, no L1 key) in
  both versions — reconfirms the API-key permission finding.
- Repo has **no** `get_api_key_nonce` usage → 1.1.2 removal is non-breaking here.

## Runtime version decision (deferred, per instruction)
Keep `lighter-sdk==1.1.1` pinned as the evidence baseline in
`apps/api/requirements-execution.txt`, `services/signer/requirements.txt`,
`services/emergency-controller/requirements.txt`. **Do NOT auto-upgrade.** 1.1.2 is the
likely runtime choice (correct testnet chain_id), but adopt it only after (a) the sequencer's
expected chain_id is confirmed with Robinhood/Lighter, and (b) the full signer suite passes
against 1.1.2. Recorded as a separate compatibility lane.
