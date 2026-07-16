// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import "../src/PurpQueuedVault.sol";
import "../src/PurpNavQuorum.sol";

interface Vm {
    function prank(address) external;
    function warp(uint256) external;
    function expectRevert(bytes4) external;
}

contract MockAsset {
    mapping(address => uint256) public balanceOf;
    mapping(address => mapping(address => uint256)) public allowance;

    function mint(address to, uint256 amount) external { balanceOf[to] += amount; }
    function approve(address spender, uint256 amount) external returns (bool) {
        allowance[msg.sender][spender] = amount; return true;
    }
    function transfer(address to, uint256 amount) external returns (bool) {
        balanceOf[msg.sender] -= amount; balanceOf[to] += amount; return true;
    }
    function transferFrom(address from, address to, uint256 amount) external returns (bool) {
        allowance[from][msg.sender] -= amount;
        balanceOf[from] -= amount; balanceOf[to] += amount; return true;
    }
}

contract PurpQueuedVaultTest {
    Vm constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));
    MockAsset asset;
    PurpQueuedVault vault;
    address user = address(0xBEEF);
    address executor = address(0xE);

    function setUp() public {
        asset = new MockAsset();
        vault = new PurpQueuedVault(
            address(asset), "Purp", "pPURP", 18, address(this), address(this),
            address(this), address(this), executor, 1 days, 2_000
        );
        asset.mint(user, 1_000e18);
        vm.prank(user); asset.approve(address(vault), type(uint256).max);
    }

    function testDepositIsQueuedAndCannotBeAllocatedBeforePricing() public {
        vm.prank(user); vault.requestDeposit(100e18);
        require(vault.totalPendingDepositAssets() == 100e18, "pending mismatch");
        vm.expectRevert(PurpQueuedVault.InsufficientIdleAssets.selector);
        vault.allocateToExecutor(1);
        vault.publishNav(0);
        vm.prank(user); vault.claimDeposit();
        require(vault.balanceOf(user) == 100e18, "shares mismatch");
    }

    function testNavChangeBoundAndStalePermissionlessWindDown() public {
        vault.publishNav(0);
        vm.prank(user); vault.requestDeposit(100e18);
        vault.publishNav(0);
        vm.prank(user); vault.claimDeposit();
        vault.publishNav(100e18);
        vm.expectRevert(PurpQueuedVault.NavOutsideBounds.selector);
        vault.publishNav(130e18);
        vm.warp(block.timestamp + 1 days + 1);
        vm.prank(address(0xCAFE)); vault.activateWindDown();
        require(vault.windDown(), "winddown inactive");
    }
}

contract PurpNavQuorumTest {
    Vm constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));

    function testTwoOfThreeReportersPublishOnce() public {
        address r1 = address(0x1); address r2 = address(0x2); address r3 = address(0x3);
        address[] memory reporters = new address[](3);
        reporters[0] = r1; reporters[1] = r2; reporters[2] = r3;
        PurpNavQuorum quorum = new PurpNavQuorum(address(this), reporters, 2);
        MockAsset asset = new MockAsset();
        PurpQueuedVault vault = new PurpQueuedVault(
            address(asset), "Purp", "pPURP", 18, address(this), address(this),
            address(quorum), address(this), address(0xE), 1 days, 2_000
        );
        uint64 deadline = uint64(block.timestamp + 1 hours);
        vm.prank(r1); quorum.approveNav(address(vault), 0, 1, deadline);
        require(vault.epoch() == 0, "published early");
        vm.prank(r2); quorum.approveNav(address(vault), 0, 1, deadline);
        require(vault.epoch() == 1, "not published");
    }
}
