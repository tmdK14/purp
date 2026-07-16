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
- independent M-of-N NAV reporter approval through `PurpNavQuorum`;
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

The repository also includes a Hardhat path for environments without Foundry:

```bash
npm install
npm run compile
```

Recommended first deployment target:

```bash
export RH_TESTNET_RPC_URL=https://rpc.testnet.chain.robinhood.com
forge create src/PurpQueuedVault.sol:PurpQueuedVault \
  --rpc-url "$RH_TESTNET_RPC_URL" \
  --private-key "$TESTNET_DEPLOYER_KEY" \
  --constructor-args <asset> <name> <symbol> <decimals> <owner> <operator> <nav-reporter> <guardian> <executor> <stale-seconds> <max-nav-change-bps>
```

For a guarded testnet deployment, copy `.env.example`, fund the throwaway
deployer from `https://faucet.testnet.chain.robinhood.com`, set three independent
NAV reporters, and run `npm run deploy:testnet`. The script refuses any chain
other than Robinhood Chain testnet (`46630`) and writes addresses to the ignored
`deployments/` directory. If no asset address is set it deploys the faucet-only
`TestnetMockUSD`; that token must never be used outside testnet.

Never commit deployment keys. Use separate owner/operator/guardian addresses and
transfer ownership to a reviewed multisig before any public test.
