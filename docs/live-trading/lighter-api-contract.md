# Robinhood Chain Lighter — Pinned API Contract (Plan 2)

**Retrieval date:** 2026-08-01
**Pinned SDK:** `lighter-sdk==1.1.1` (`apps/api/requirements-execution.txt`); latest on PyPI is `1.1.2` (not adopted in Plan 2). SDK source confirmed against the **`v1.1.1` git tag** of `elliottech/lighter-python`.
**Scope:** the Robinhood Chain Lighter deployment only. The original Ethereum-anchored Lighter (`*.zklighter.elliot.ai`) is referenced solely to explain shared SDK/API shape.

Each fact below carries a provenance tag:

- **[DOC]** verified from official Lighter/Robinhood documentation.
- **[LIVE]** verified from a live official endpoint on the retrieval date.
- **[SDK 1.1.1]** confirmed from the pinned SDK source at the `v1.1.1` tag.
- **[INFER]** inferred/assumed; **NOT officially guaranteed**; must be confirmed by the manual testnet smoke test (reads) or deferred to Plan 3 (submission).

Nothing tagged **[INFER]** may be treated as guaranteed behavior in code comments or user-facing text.

---

## 1. Deployments & endpoints

| Item | Value | Provenance |
|---|---|---|
| Mainnet API base | `https://api.rh.lighter.xyz` | **[LIVE]** `GET /api/v1/systemConfig` → 200 |
| Testnet API base | `https://api.rh-testnet.lighter.xyz` | **[LIVE]** `GET /api/v1/orderBookDetails` → 200 with live markets |
| Mainnet chain id | `4663` (`0x1237`) | **[LIVE]** `layer1BasicInfo`; RPC `eth_chainId` |
| Testnet chain id | `46630` (`0xb626`) | **[LIVE]** RPC `rpc.testnet.chain.robinhood.com` `eth_chainId` |
| ZkLighter contract (mainnet) | `0x94bAB9693Ba2f6358507eFfcbd372b0660AFfF9d` | **[LIVE]** `layer1BasicInfo` |
| Base-collateral (USDG) contract (mainnet) | `0x5fc5360D0400a0Fd4f2af552ADD042D716F1d168` (API field labelled `USDCContract`) | **[LIVE]** `layer1BasicInfo`. Do **not** infer the token symbol from the field name. |
| Node stack | Arbitrum Nitro (`nitro/v3.11.3-rc.8`) | **[LIVE]** `web3_clientVersion` |

**Base-URL selection rule:** `lighter_environment ∈ {testnet, mainnet}` in settings selects the base URL. Never hardcode `zklighter.elliot.ai`.

## 2. Accounts & subaccounts

- One master account per L1 wallet; multiple sub-accounts, each a distinct integer `account_index`. **[DOC]**
- Lookups: `accountsByL1Address`, `account?by=index&value=...`, `accountsByL1Address`. **[DOC]**
- Up to 256 API keys per account/subaccount; indexes 0–3 reserved for Lighter's own UIs. **[DOC]**
- **Per-agent isolation** = one dedicated sub-account + one dedicated API key per agent. **[DOC]** / mapping to `LiveAgent.venue_account_index` + `venue_api_key_index` is a Purp design choice.

## 3. Market metadata & precision — `orderBookDetails`

**[LIVE]** testnet sample (ETH), retrieved 2026-08-01:

```json
{"symbol":"ETH","market_id":0,"market_type":"perp","status":"active",
 "taker_fee":"0.0000","maker_fee":"0.0000","liquidation_fee":"1.0000",
 "min_base_amount":"0.0050","min_quote_amount":"10.000000",
 "order_quote_limit":"281474976.710655",
 "supported_size_decimals":4,"supported_price_decimals":2,"supported_quote_decimals":6,
 "size_decimals":4,"price_decimals":2,"quote_multiplier":1,"multiplier":"1.000..."}
```

Fields the adapter consumes: `market_id`, `symbol`, `status`, `supported_size_decimals`, `supported_price_decimals`, `min_base_amount`, `min_quote_amount`, `taker_fee`, `maker_fee`. **[LIVE]/[DOC]**

Precision rule **[DOC]**:
- `base_amount = round(size · 10^supported_size_decimals)` (integer);
- `price = round(px · 10^supported_price_decimals)` (integer);
- minimum enforced = **max** of `min_base_amount` (base terms) and `min_quote_amount` (quote/USDG terms); **[DOC]** minimums apply to maker orders — for our IOC taker orders, treat both as hard pre-submit floors anyway (conservative).
- Plan 2 does the conversion with `Decimal.quantize` (never float). Rounding direction is a Purp protective rule (§8), not a venue rule.

## 4. Order model (`sendTx` create-order)

Order struct wire fields **[DOC]** (`data-structures-constants-and-errors`):
`OrderIndex(i)`, `ClientOrderIndex(u)`, `OwnerAccountId(a)`, `InitialBaseAmount(is)`, `Price(p, uint32)`, `RemainingBaseAmount(rs)`, `IsAsk(ia)`, `Type(ot)`, `TimeInForce(f)`, `ReduceOnly(ro)`, `TriggerPrice(tp)`, `Expiry(e)`, `Status(st)`, integrator fee fields.

Order types **[DOC]/[SDK 1.1.1]**: LIMIT 0, MARKET 1, STOP_LOSS 2, STOP_LOSS_LIMIT 3, TAKE_PROFIT 4, TAKE_PROFIT_LIMIT 5, TWAP 6.
Time-in-force **[DOC]/[SDK 1.1.1]**: IOC 0, GTT 1, POST_ONLY 2.
**Purp V1 uses only LIMIT(0) + IOC(0), explicit `price`, `reduce_only` per direction.** MARKET(1) and all `create_market_order*` helpers are forbidden.

For a taker order, `price` is the **worst acceptable price**; the sequencer cancels if it cannot match at that price or better. **[DOC]** This is exactly the slippage-bounded marketable-limit semantics.

## 5. SDK signing shape **[SDK 1.1.1]**

Confirmed at tag `v1.1.1`:
- `ORDER_TYPE_LIMIT = 0`, `ORDER_TIME_IN_FORCE_IMMEDIATE_OR_CANCEL = 0`.
- `DEFAULT_28_DAY_ORDER_EXPIRY = -1`, `DEFAULT_IOC_EXPIRY = 0` (these are **sentinels**, not millisecond timestamps).
- **Signing and submission are separate calls**: `sign_create_order(...) -> (tx_type, tx_info, tx_hash, error)` (line 474) builds and signs the payload; `send_tx(tx_type, tx_info)` (called inside `create_order`, line 663) transmits it. `cancel_order(market_index, order_index, ...)` (line 967) likewise signs then sends.
- `create_auth_token_with_expiry(deadline, api_key_index)` (line 443) mints a read/trade auth token from the API private key (max 8h). Read-only tokens have a separate longer-lived form (§8 of the Plan-1 verification report).
- `SignerClient(url, api_private_keys={idx: key}, account_index)` requires a raw private key in memory. **This construction is prohibited in Plan 2 API/worker code** — it belongs behind the Plan 3 signer. Plan 2 uses only the *payload-building* half via a `SignerPort`.

**Design consequence:** the `sign_create_order`/`send_tx` split is the seam that lets `OrderPreparationGateway` build a canonical payload (Plan 2) while `VenueSubmissionGateway` transmits an already-signed payload (Plan 3 wiring).

**[INFER]** The pinned `1.1.1` binary signer targets the elliot.ai signing domain; whether the identical signer/binary is valid for the Robinhood Chain Lighter signing domain must be confirmed on testnet in Plan 3 before any submission. Plan 2 never signs, so this does not block Plan 2.

## 6. Order status & transaction status **[DOC]**

Order status codes: InProgress 0, Pending 1, ActiveLimit 2, **Filled 3**, **Canceled 4**, Canceled_PostOnly 5, **Canceled_ReduceOnly 6**, Canceled_PositionNotAllowed 7, Canceled_MarginNotAllowed 8, **Canceled_TooMuchSlippage 9**, **Canceled_NotEnoughLiquidity 10**, Canceled_SelfTrade 11, **Canceled_Expired 12**, Canceled_OCO 13, Canceled_Child 14, Canceled_Liquidation 15, Canceled_InvalidBalance 16.

Transaction status: 0 Failed, 1 Pending, 2 Executed, 3 Pending-Final.

Mapping to Purp `OrderState` (Purp design, applied via `assert_order_transition(..., via_reconciliation=True)`):
| Venue | Purp OrderState |
|---|---|
| ActiveLimit(2) with remaining | `ACKNOWLEDGED` |
| Filled(3) | `FILLED` |
| Partially filled then Canceled(4/9/10/12) with `RemainingBaseAmount>0` | terminal `CANCELLED`/`EXPIRED` **with nonzero cumulative filled** (see §Partial fills) |
| Canceled_ReduceOnly(6)/PositionNotAllowed(7)/Margin(8)/InvalidBalance(16) | `REJECTED` |
| No authoritative status after transmit | `UNKNOWN` |

## 7. Error codes **[DOC]**

Business errors 21100–213xx. Reconciliation-relevant: 21104 invalid nonce, 21105 non-increasing batch nonce, 21109 api key not found, 21111 pre-liquidation (tx rejected unless it improves health), 21112 in-liquidation, 21120 invalid signature, 21134 invalid fee. Full table mirrored into fixtures.

## 8. Nonce, client-order-index, rate limits **[DOC]**

- Nonce is **per API key**; obtain via `nextNonce`; **never inferred locally**. Increments on sequencer-accepted taker orders even when later cancelled; does not increment on API-level rejects. `SkipNonce` optional (`2^47-1 > new > old`, cap `2^48-1`). **[DOC]**
- `client_order_index` is a caller-supplied **uint48** used for cancels and reconciliation. If absent it defaults to 0 and the exchange `trade_id` must be used instead. **[DOC]** → Purp always supplies a deterministic non-zero index (allocation strategy in §"Client order index").
- Rate limits **[DOC]**: standard 60 req/min; weighted tiers for premium (`sendTx`/`nextNonce` weight 6, `trades` 600, `accountInactiveOrders` 100, others 300); limits scoped to IP **and** L1 address; authenticated reads drop the IP limit. WS: 200 client msgs/min, `sendTx` exempt. Respect `Retry-After` on 429.

## 9. Deposits / withdrawals (context only — NOT built in Plan 2/3) **[DOC]**

ERC-20 `approve`+`deposit` on the ZkLighter contract, user-signed on the host chain. Secure withdrawals only to the account's own L1 address (API-key-signable); fast withdrawals/transfers to other addresses require the wallet key. Plan 4 scope.

## 10. Assumptions requiring testnet verification **[INFER]**

1. Whether the RH-testnet deployment exposes the identical `orderBookDetails`/`account`/`accountActiveOrders`/`accountInactiveOrders`/`trades`/`positions`/`nextNonce` schema as documented for the elliot.ai deployment. (Reads confirmed present for `orderBookDetails`, `systemConfig`, `layer1BasicInfo`; the rest to be probed by the smoke test.)
2. Exact `order_expiry` value required for an IOC order on this deployment (SDK sentinel `0` vs an explicit 5min–30d ms timestamp). Plan 2 populates a valid value; the correct one is verified in Plan 3 before submission.
3. Reduce-only partial-fill-then-cancel status sequence and the precise `RemainingBaseAmount` semantics under IOC.
4. Whether an integrator-fee approval is required/available on the RH deployment and its unit convention.
5. Lost-acknowledgement behavior (does a syntactically-accepted-but-untransmitted order ever appear later): drives the UNKNOWN reconciliation window. Assumed worst-case (may appear) → we never resubmit and always reconcile by `client_order_index`.

## 11. Fixtures

Sanitized fixtures live under `apps/api/app/tests/fixtures/lighter/`. They contain **no** real account ids, API keys, tokens, wallet addresses, or tx signatures (synthetic placeholders only). Each fixture header records the shape's provenance ([DOC] struct vs [LIVE] sample).
