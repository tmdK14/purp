# Purp Robinhood Chain vaults

This directory is a **testnet-only, unaudited Phase 5 scaffold**. It must not
accept real deposits until contract tests, independent audit, operational
runbooks, oracle/NAV review, legal review, and a guarded testnet soak complete.

`PurpQueuedVault` provides:

- next-epoch pricing for deposits and redemptions;
- fungible vault shares;
- one configured executor bridge destination;
- pending-deposit segregation from deployable capital;
- bounded NAV updates;
- operator, guardian, and owner role separation;
- permissionless wind-down after stale NAV updates;
- no management, performance, or deposit fee in the contract.

Robinhood Chain network configuration is in
`config/robinhood-chain.json`. Mainnet uses chain ID `4663`; testnet uses
`46630`. The published mainnet USDG address is recorded for reference, while the
testnet asset must be supplied explicitly at deployment.

Compile:

```bash
forge build
```

Recommended first deployment target:

```bash
export RH_TESTNET_RPC_URL=https://rpc.testnet.chain.robinhood.com
forge create src/PurpQueuedVault.sol:PurpQueuedVault \
  --rpc-url "$RH_TESTNET_RPC_URL" \
  --private-key "$TESTNET_DEPLOYER_KEY" \
  --constructor-args <asset> <name> <symbol> <decimals> <owner> <operator> <guardian> <executor> <stale-seconds> <max-nav-change-bps>
```

Never commit deployment keys. Use separate owner/operator/guardian addresses and
transfer ownership to a reviewed multisig before any public test.
