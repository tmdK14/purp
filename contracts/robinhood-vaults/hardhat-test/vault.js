const { expect } = require("chai");
const { ethers } = require("hardhat");

describe("PurpQueuedVault", function () {
  async function fixture() {
    const [owner, operator, guardian, executor, user, reporter1, reporter2, reporter3] = await ethers.getSigners();
    const asset = await ethers.deployContract("TestnetMockUSD");
    const quorum = await ethers.deployContract("PurpNavQuorum", [
      owner.address, [reporter1.address, reporter2.address, reporter3.address], 2,
    ]);
    const vault = await ethers.deployContract("PurpQueuedVault", [
      await asset.getAddress(), "Purp", "pPURP", 6, owner.address, operator.address,
      await quorum.getAddress(), guardian.address, executor.address, 86400, 2000,
    ]);
    await asset.connect(user).faucet(1000n * 10n ** 6n);
    await asset.connect(user).approve(await vault.getAddress(), ethers.MaxUint256);
    return { owner, operator, guardian, executor, user, reporter1, reporter2, asset, quorum, vault };
  }

  async function publish(f, assets, round) {
    const deadline = BigInt((await ethers.provider.getBlock("latest")).timestamp + 3600);
    await f.quorum.connect(f.reporter1).approveNav(await f.vault.getAddress(), assets, round, deadline);
    await f.quorum.connect(f.reporter2).approveNav(await f.vault.getAddress(), assets, round, deadline);
  }

  it("segregates pending deposits until quorum-priced", async function () {
    const f = await fixture();
    await f.vault.connect(f.user).requestDeposit(100n * 10n ** 6n);
    expect(await f.vault.totalPendingDepositAssets()).to.equal(100n * 10n ** 6n);
    await expect(f.vault.connect(f.operator).allocateToExecutor(1)).to.be.revertedWithCustomError(
      f.vault, "InsufficientIdleAssets"
    );
    await publish(f, 0, 1);
    await f.vault.connect(f.user).claimDeposit();
    expect(await f.vault.balanceOf(f.user.address)).to.equal(100n * 10n ** 6n);
  });

  it("requires quorum, blocks replay, bounds NAV, and permits stale wind-down", async function () {
    const f = await fixture();
    const deadline = BigInt((await ethers.provider.getBlock("latest")).timestamp + 3600);
    await f.quorum.connect(f.reporter1).approveNav(await f.vault.getAddress(), 0, 1, deadline);
    expect(await f.vault.epoch()).to.equal(0);
    await f.quorum.connect(f.reporter2).approveNav(await f.vault.getAddress(), 0, 1, deadline);
    expect(await f.vault.epoch()).to.equal(1);
    await expect(
      f.quorum.connect(f.reporter1).approveNav(await f.vault.getAddress(), 0, 1, deadline)
    ).to.be.revertedWithCustomError(f.quorum, "InvalidConfiguration");

    await f.vault.connect(f.user).requestDeposit(100n * 10n ** 6n);
    await publish(f, 0, 2);
    await f.vault.connect(f.user).claimDeposit();
    await publish(f, 100n * 10n ** 6n, 3);
    const badDeadline = BigInt((await ethers.provider.getBlock("latest")).timestamp + 3600);
    await f.quorum.connect(f.reporter1).approveNav(await f.vault.getAddress(), 130n * 10n ** 6n, 4, badDeadline);
    await expect(
      f.quorum.connect(f.reporter2).approveNav(await f.vault.getAddress(), 130n * 10n ** 6n, 4, badDeadline)
    ).to.be.revertedWithCustomError(f.vault, "NavOutsideBounds");

    await ethers.provider.send("evm_increaseTime", [86401]);
    await ethers.provider.send("evm_mine");
    await f.vault.connect(f.user).activateWindDown();
    expect(await f.vault.windDown()).to.equal(true);
  });
});
