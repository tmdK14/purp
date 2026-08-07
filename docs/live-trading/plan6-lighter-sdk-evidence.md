# Plan 6 — Lighter SDK inspection evidence package (reproducible)

Date: 2026-08-03. All results below were produced **offline** (no venue submission)
against the official SDK. This package deliberately does **not** overstate: it separates
what is measured from what remains unverified (needs Lighter's live testnet).

## 1. Provenance (reproducible)

| Item | Value |
|---|---|
| Package | `lighter-sdk` (pinned `requirements-execution.txt`) |
| Version | `1.1.1` |
| Install command | `python -m pip install "lighter-sdk==1.1.1"` |
| Wheel | `lighter_sdk-1.1.1-py3-none-any.whl` (27,796,314 bytes) |
| Wheel SHA-256 | `dcd63f7ed976cba7fe0e07394c4c600a433eb3a9033e5166523bae37f4ce455a` |
| Native signer (win) | `lighter/signers/lighter-signer-windows-amd64.dll` |
| DLL SHA-256 | `e36c6df7f16bcb72b26c9d1cfe4f59319b323debe96f391d9746567f37cad35b` |
| Native (linux amd64) | `lighter-signer-linux-amd64.so` SHA-256 `94d93358a2be15a91fc20188fe90508a2fdd2f30639a5c7edfa499c1f71cc1ad` |
| Native (darwin arm64) | `lighter-signer-darwin-arm64.dylib` SHA-256 `28fe772324b214af9b3eee6dd59d9ab94ae69002075187fa756fdb8ca1242496` |

Signing is performed by a bundled Go binary via ctypes; there is no pure-Python signer.

## 2. The 80-byte object — what it is (and is not)

`sign_create_order` / `sign_cancel_order` return `(tx_type, tx_info, tx_hash, err)`. The
native `SignedTxResponse` carries separate fields (per the `.h`): `err`, `txInfo`, `txHash`,
`messageToSign`. `tx_info` is a JSON object:

```
{AccountIndex, ApiKeyIndex, MarketIndex, ClientOrderIndex, BaseAmount, Price, IsAsk,
 Type, TimeInForce, ReduceOnly, TriggerPrice, OrderExpiry, ExpiredAt, Nonce,
 Sig:"<base64>", L2TxAttributes}
```

- The **`Sig`** field decodes to **80 bytes**. It is a **distinct field**, separate from the
  order payload fields, from `txHash`, and from `messageToSign`. Therefore the 80 bytes are
  the **signature primitive** (the signature over the tx), **not** a full serialized tx and
  **not** the transaction encoding (that is the surrounding JSON).
- The signature is produced by the **Lighter API key**, whose keypair from
  `GenerateAPIKey()` is **40-byte private / 40-byte public** — i.e. **not** an Ethereum
  secp256k1 key (32-byte priv / 33- or 65-byte pub). It is a Lighter-native curve.

**Corrected conclusion (was overstated as "cryptographically impossible"):** the accurate,
evidence-based statement is that **Lighter orders are signed by the Lighter-native API key
(40-byte, 80-byte signature), by protocol design — never by the Ethereum owner key.** Privy
custodies an Ethereum secp256k1 wallet, which in Lighter's model is the *account owner* key
(used for transfer / API-key registration), not the order-signing key. So Privy is not the
order signer for architectural **and** cryptographic reasons; a Privy secp256k1 signature is
not the 80-byte Lighter-native signature. (What the exact 80-byte scheme is — e.g. Schnorr
over a zk curve — is not fully characterized here and is not needed for the conclusion.)

## 3. Two chain-ID layers (corrected — do NOT conclude "wrong chain")

- The SDK derives its value in `SignerClient.__init__`:
  `self.chain_id = 304 if ("mainnet" in url or "api" in url) else 300`.
- **`SignCreateOrder(...)` takes NO chain_id argument** (verified in the `.h`). `chain_id`
  is passed to the native layer **only** via `CreateClient(url, key, chainId, apiKeyIndex,
  accountIndex)`, which requires the venue URL.
- Therefore `300/304` is a **Lighter rollup / signing-domain / environment identifier**,
  a *different layer* from the Robinhood **EVM** chain id `46630` (used by the RPC). They are
  not interchangeable. My earlier "forced chain_id=46630" test was **meaningless** — the
  value was never passed to the signer (no `CreateClient` call), so it did not enter the
  signature. **Do not replace 300/304 with 46630.**
- Unverified (needs network / Lighter): whether `300/304` is folded into the signed order
  message by the DLL, and which value Robinhood-Chain Lighter expects. Keep these separate:
  Robinhood EVM chain id (`46630`), Robinhood RPC, Lighter environment, Lighter API URL,
  Lighter signing-domain id (`300/304`).

## 4. API-key permission boundary (measured — corrects "cannot withdraw")

Signed **offline with the API key only** (no owner eth key), unless noted. "SIGNED" = the
native signer produced an 80-byte signature.

| Operation | API-key sig produced | Owner eth key required (SDK arg) | Purp exposes it | Evidence |
|---|---|---|---|---|
| create_order | **yes** (with valid expiry) | no | yes (closed set) | `sign_create_order` → SIGNED |
| cancel_order | **yes** | no | yes | SIGNED (Sig 80B) |
| cancel_all_orders | **yes** | no | yes | SIGNED (Sig 80B) |
| **withdraw** | **YES** (`asset_index≥1`) | **no** | **NO** | `sign_withdraw(1,0,1000000)` → SIGNED (80B), fields `FromAccountIndex, ApiKeyIndex, AssetIndex, RouteType, Amount, ExpiredAt` |
| update_leverage | **yes** | no | no | SIGNED (Sig 80B) |
| create_sub_account | **yes** | no | no | SIGNED (Sig 80B) |
| transfer | signs with a provided eth key | **yes** (`eth_private_key` arg) | no | `sign_transfer(...)` needs the eth key to co-sign |
| change_api_key (register/rotate) | signs with a provided eth key | **yes** (`eth_private_key` arg) | no | `sign_change_api_key(eth_key, pubkey)` |

**Corrected security conclusion:** the claim "a compromised API key cannot withdraw funds"
is **FALSE at the SDK level** — `SignWithdraw` needs only the API key + account index. So an
attacker holding the API key **can** construct a signed withdrawal. What is **not yet known**
(needs Lighter testnet): whether the venue accepts an API-key-signed withdrawal and, if so,
whether funds can only go to the account's registered owner L1 address (which would limit
theft). **Until proven, assume the API key has broader protocol capability than Purp's 3-op
interface — including withdrawal.** Purp's closed 3-op union (create/cancel/cancel-all) is
mandatory but is **not** a substitute for a protocol-level permission guarantee.

By contrast, `transfer` and `change_api_key` (API-key registration/rotation) require the
**owner eth key** — confirming Privy (owner wallet) is the correct place for API-key
lifecycle and account management.

## 5. Native signing surface (for the signer-service allowlist)

From the `.h`, the native library exposes many `Sign*` functions (create/cancel/modify
orders, cancel-all, withdraw, transfer, update leverage/margin, create sub-account, public
pool mint/burn, stake/unstake, change pubkey, auth token). The Purp signer service must
**allowlist only** the verified order operations and reject every other native `Sign*` call
— in particular `SignWithdraw`, `SignTransfer`, `SignChangePubKey` must never be reachable
through the signer's request interface.

## 6. Still blocked (needs Lighter/Robinhood, network)

Signing-domain/chain-id acceptance for Robinhood-Chain Lighter; whether the pinned SDK/DLL is
the correct one for Robinhood Chain; Lighter API endpoint; funded testnet account +
account/API-key index allocation; whether an API-key withdrawal is venue-accepted and
address-constrained; the deposit/withdraw + USDG bridge. See the vendor message in
`docs/live-trading/plan6-lighter-vendor-questions.md`.
