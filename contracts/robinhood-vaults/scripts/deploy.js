const fs = require("fs");
const path = require("path");
const hre = require("hardhat");

function required(name) {
  const value = process.env[name];
  if (!value) throw new Error(`${name} is required`);
  return value;
}

async function main() {
  const network = await hre.ethers.provider.getNetwork();
  if (network.chainId !== 46630n) throw new Error(`refusing non-testnet chain ${network.chainId}`);
  const [deployer] = await hre.ethers.getSigners();
  const balance = await hre.ethers.provider.getBalance(deployer.address);
  if (balance === 0n) throw new Error("deployer has no testnet ETH; use the Robinhood Chain faucet");

  let assetAddress = process.env.RH_TESTNET_ASSET_ADDRESS;
  if (!assetAddress) {
    const mock = await hre.ethers.deployContract("TestnetMockUSD");
    await mock.waitForDeployment();
    assetAddress = await mock.getAddress();
  }
  const reporters = required("RH_NAV_REPORTERS").split(",").map((v) => v.trim()).filter(Boolean);
  const threshold = Number(process.env.RH_NAV_THRESHOLD || "2");
  if (threshold < 1 || threshold > reporters.length) throw new Error("invalid NAV threshold");
  const owner = required("RH_VAULT_OWNER");
  const quorum = await hre.ethers.deployContract("PurpNavQuorum", [owner, reporters, threshold]);
  await quorum.waitForDeployment();
  const vault = await hre.ethers.deployContract("PurpQueuedVault", [
    assetAddress, process.env.RH_VAULT_NAME || "Purp Agent Vault",
    process.env.RH_VAULT_SYMBOL || "pPURP", Number(process.env.RH_ASSET_DECIMALS || "6"),
    owner, required("RH_VAULT_OPERATOR"), await quorum.getAddress(),
    required("RH_VAULT_GUARDIAN"), required("RH_EXECUTOR_BRIDGE"),
    Number(process.env.RH_NAV_STALE_SECONDS || "86400"),
    Number(process.env.RH_MAX_NAV_CHANGE_BPS || "2000"),
  ]);
  await vault.waitForDeployment();
  const deployment = {
    chainId: Number(network.chainId), deployer: deployer.address, asset: assetAddress,
    navQuorum: await quorum.getAddress(), vault: await vault.getAddress(),
    block: await hre.ethers.provider.getBlockNumber(), deployedAt: new Date().toISOString(),
  };
  const output = path.join(__dirname, "..", "deployments", "robinhood-testnet.json");
  fs.mkdirSync(path.dirname(output), { recursive: true });
  fs.writeFileSync(output, JSON.stringify(deployment, null, 2) + "\n");
  console.log(JSON.stringify(deployment, null, 2));
}

main().catch((error) => { console.error(error); process.exitCode = 1; });
