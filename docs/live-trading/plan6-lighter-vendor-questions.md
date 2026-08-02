# Ready-to-send: Robinhood / Lighter integration questions (testnet)

> Copy/paste to the Robinhood-Chain Lighter team (dev support / Discord / partner contact).
> Context we already have: Robinhood Chain testnet EVM chain id `46630`, RPC
> `https://rpc.testnet.chain.robinhood.com` (verified `eth_chainId` = 0xb626); pinned
> `lighter-sdk==1.1.1` whose SDK derives a Lighter chain id of `300` (testnet) / `304`
> (mainnet) from the API URL.

---

Subject: Robinhood-Chain Lighter — testnet integration + signing/permission questions

We are integrating automated trading against Robinhood-Chain Lighter on **testnet**, using
Privy for Ethereum/L1 wallet custody and the Lighter SDK for order signing. Could you confirm:

**Endpoints & environment**
1. The official **Robinhood Lighter testnet API base URL** (REST + WebSocket).
2. The relationship between the Robinhood **EVM chain id `46630`** and the Lighter SDK's
   **`300`/`304`** — is `300/304` a Lighter rollup/signing-domain id that coexists with the
   EVM chain id, and which value must appear in signed order/withdraw messages on testnet?
3. The **current supported SDK name + version** for Robinhood Chain (is `lighter-sdk==1.1.1`
   correct, or is there a Robinhood-specific SDK/native signer?).

**Signing**
4. The **canonical order and cancel signing format**: preimage fields + ordering, hash
   algorithm, signature scheme/curve, and the exact `Sig` encoding (we observe an 80-byte
   `Sig` from the SDK's native signer).
5. Whether an **externally produced signature** can be submitted, or the official native
   signer is required.

**API keys**
6. **API-key generation format** (we observe 40-byte private/public keys from
   `GenerateAPIKey()`).
7. The **API-key registration transaction** (we see `SignChangePubKey` requires the owner
   Ethereum key) — confirm the owner-signed flow and how the public key is registered.
8. **API-key rotation and revocation** flow, and what signs each.
9. The **complete list of operations an API key can authorize** on testnet.

**Permissions & funds (critical)**
> Already established from Lighter docs/SDK: an API key **can** sign a secure withdrawal,
> and secure withdrawals are **limited to the account's original L1 address**. We only need
> Robinhood-deployment confirmation below.
10. On the **Robinhood** testnet deployment, confirm withdrawals signed by an API key are
    constrained to the account's registered owner L1 address (no attacker redirection), and
    list any other API-key-signable operation that moves or risks collateral.
11. Can an API key sign a **transfer/subaccount transfer**, or is the owner key required
    (we observe `SignTransfer` takes an owner eth key)?

**Accounts & funding**
12. **Account index and API-key index** allocation rules; **subaccount** behavior.
13. **Nonce** behavior (per API key? via `nextNonce`? increment/replay semantics).
14. The official **deposit contract**, the **USDG** token address + decimals, the **allowance
    spender**, the **settlement/finality** process, and the **withdrawal flow** on testnet.

Thank you — we are ready to run a minimal testnet order/withdraw round-trip once these are
confirmed.
