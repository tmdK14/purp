// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

interface INavVault {
    function publishNav(uint256 managedAssets) external;
}

/// @notice Onchain M-of-N approval gate for NAV publications.
/// @dev Configure this contract as a vault's navReporter. Reporters should be
///      independent services/organizations; owner should be a reviewed multisig.
contract PurpNavQuorum {
    address public owner;
    uint16 public threshold;
    uint16 public reporterCount;
    mapping(address => bool) public reporter;
    mapping(bytes32 => uint16) public approvals;
    mapping(bytes32 => mapping(address => bool)) public approvedBy;
    mapping(bytes32 => bool) public executed;
    mapping(address => uint64) public lastRound;

    event ReporterSet(address indexed reporter, bool enabled);
    event ThresholdSet(uint16 threshold);
    event NavApproved(bytes32 indexed proposal, address indexed vault, uint64 round, address reporter);
    event NavExecuted(bytes32 indexed proposal, address indexed vault, uint64 round, uint256 managedAssets);

    error Unauthorized();
    error InvalidConfiguration();
    error AlreadyApproved();
    error AlreadyExecuted();
    error Expired();

    constructor(address owner_, address[] memory reporters_, uint16 threshold_) {
        if (owner_ == address(0) || threshold_ == 0 || threshold_ > reporters_.length) {
            revert InvalidConfiguration();
        }
        owner = owner_;
        threshold = threshold_;
        for (uint256 i; i < reporters_.length; ++i) {
            if (reporters_[i] == address(0) || reporter[reporters_[i]]) revert InvalidConfiguration();
            reporter[reporters_[i]] = true;
            reporterCount += 1;
            emit ReporterSet(reporters_[i], true);
        }
    }

    function proposalHash(address vault, uint256 managedAssets, uint64 round, uint64 deadline)
        public view returns (bytes32)
    {
        return keccak256(abi.encode(block.chainid, address(this), vault, managedAssets, round, deadline));
    }

    function approveNav(address vault, uint256 managedAssets, uint64 round, uint64 deadline) external {
        if (!reporter[msg.sender]) revert Unauthorized();
        if (deadline < block.timestamp) revert Expired();
        if (vault == address(0) || round <= lastRound[vault]) revert InvalidConfiguration();
        bytes32 proposal = proposalHash(vault, managedAssets, round, deadline);
        if (executed[proposal]) revert AlreadyExecuted();
        if (approvedBy[proposal][msg.sender]) revert AlreadyApproved();
        approvedBy[proposal][msg.sender] = true;
        uint16 count = ++approvals[proposal];
        emit NavApproved(proposal, vault, round, msg.sender);
        if (count >= threshold) {
            executed[proposal] = true;
            lastRound[vault] = round;
            INavVault(vault).publishNav(managedAssets);
            emit NavExecuted(proposal, vault, round, managedAssets);
        }
    }

    function setReporter(address account, bool enabled) external {
        if (msg.sender != owner) revert Unauthorized();
        if (account == address(0)) revert InvalidConfiguration();
        if (reporter[account] != enabled) {
            reporterCount = enabled ? reporterCount + 1 : reporterCount - 1;
            reporter[account] = enabled;
        }
        emit ReporterSet(account, enabled);
    }

    function setThreshold(uint16 threshold_) external {
        if (msg.sender != owner || threshold_ == 0 || threshold_ > reporterCount) revert InvalidConfiguration();
        threshold = threshold_;
        emit ThresholdSet(threshold_);
    }

    function transferOwnership(address nextOwner) external {
        if (msg.sender != owner) revert Unauthorized();
        if (nextOwner == address(0)) revert InvalidConfiguration();
        owner = nextOwner;
    }
}
