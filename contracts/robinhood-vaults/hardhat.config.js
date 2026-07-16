require("dotenv").config();
require("@nomicfoundation/hardhat-toolbox");

const privateKey = process.env.RH_TESTNET_DEPLOYER_KEY || "";

module.exports = {
  solidity: { version: "0.8.24", settings: { optimizer: { enabled: true, runs: 200 } } },
  paths: { sources: "./src", tests: "./hardhat-test", cache: "./hh-cache", artifacts: "./hh-artifacts" },
  networks: {
    robinhoodTestnet: {
      url: process.env.RH_TESTNET_RPC_URL || "https://rpc.testnet.chain.robinhood.com",
      chainId: 46630,
      accounts: privateKey ? [privateKey] : [],
    },
  },
  etherscan: {
    apiKey: { robinhoodTestnet: "empty" },
    customChains: [{
      network: "robinhoodTestnet", chainId: 46630,
      urls: {
        apiURL: "https://explorer.testnet.chain.robinhood.com/api/",
        browserURL: "https://explorer.testnet.chain.robinhood.com/",
      },
    }],
  },
};
