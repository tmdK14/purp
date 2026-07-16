// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

interface IERC20Like {
    function transfer(address to, uint256 amount) external returns (bool);
    function transferFrom(address from, address to, uint256 amount) external returns (bool);
}

/// @title PurpQueuedVault
/// @notice Testnet-first, fee-free queued share vault for offchain perp execution.
/// @dev UNAUDITED. The operator reports managed NAV; an independent guardian and
///      permissionless stale wind-down prevent an absent operator from accepting
///      more deposits indefinitely. Pending deposits are priced at the next NAV
///      epoch and are excluded from capital that can be sent to the executor.
contract PurpQueuedVault {
    struct PendingRequest {
        uint128 amount;
        uint64 unlockEpoch;
    }

    string public name;
    string public symbol;
    uint8 public immutable decimals;
    IERC20Like public immutable asset;

    address public owner;
    address public operator;
    address public navReporter;
    address public guardian;
    address public executorBridge;

    uint256 public totalSupply;
    mapping(address => uint256) public balanceOf;
    mapping(address => mapping(address => uint256)) public allowance;

    uint64 public epoch;
    uint64 public lastNavUpdate;
    uint64 public immutable staleAfter;
    uint16 public immutable maxNavChangeBps;
    bool public windDown;
    uint256 public reportedManagedAssets;
    uint256 public totalPendingDepositAssets;
    mapping(uint64 => uint256) public pricePerShareByEpoch;
    mapping(address => PendingRequest) public pendingDeposits;
    mapping(address => PendingRequest) public pendingRedemptions;

    uint256 private locked = 1;

    event Transfer(address indexed from, address indexed to, uint256 amount);
    event Approval(address indexed owner, address indexed spender, uint256 amount);
    event DepositRequested(address indexed user, uint256 assets, uint64 unlockEpoch);
    event DepositClaimed(address indexed user, uint256 assets, uint256 shares, uint64 epoch);
    event RedemptionRequested(address indexed user, uint256 shares, uint64 unlockEpoch);
    event RedemptionClaimed(address indexed user, uint256 shares, uint256 assets, uint64 epoch);
    event NavPublished(uint64 indexed epoch, uint256 managedAssets, uint256 pricePerShare);
    event AllocatedToExecutor(uint256 assets);
    event ReturnedFromExecutor(uint256 assets);
    event WindDownActivated(address indexed caller);
    event RolesUpdated(address operator, address navReporter, address guardian, address executorBridge);

    error Unauthorized();
    error InvalidAddress();
    error InvalidAmount();
    error ActiveRequest();
    error NotReady();
    error VaultWindingDown();
    error NavOutsideBounds();
    error InsufficientIdleAssets();
    error TransferFailed();
    error Reentrancy();

    modifier onlyOwner() {
        if (msg.sender != owner) revert Unauthorized();
        _;
    }

    modifier onlyOperator() {
        if (msg.sender != operator) revert Unauthorized();
        _;
    }

    modifier onlyNavReporter() {
        if (msg.sender != navReporter) revert Unauthorized();
        _;
    }

    modifier nonReentrant() {
        if (locked != 1) revert Reentrancy();
        locked = 2;
        _;
        locked = 1;
    }

    constructor(
        address asset_,
        string memory name_,
        string memory symbol_,
        uint8 decimals_,
        address owner_,
        address operator_,
        address navReporter_,
        address guardian_,
        address executorBridge_,
        uint64 staleAfter_,
        uint16 maxNavChangeBps_
    ) {
        if (
            asset_ == address(0) || owner_ == address(0) || operator_ == address(0) || navReporter_ == address(0)
                || guardian_ == address(0) || executorBridge_ == address(0)
        ) revert InvalidAddress();
        if (staleAfter_ == 0 || maxNavChangeBps_ == 0 || maxNavChangeBps_ > 10_000) {
            revert InvalidAmount();
        }
        asset = IERC20Like(asset_);
        name = name_;
        symbol = symbol_;
        decimals = decimals_;
        owner = owner_;
        operator = operator_;
        navReporter = navReporter_;
        guardian = guardian_;
        executorBridge = executorBridge_;
        staleAfter = staleAfter_;
        maxNavChangeBps = maxNavChangeBps_;
        lastNavUpdate = uint64(block.timestamp);
    }

    function approve(address spender, uint256 amount) external returns (bool) {
        allowance[msg.sender][spender] = amount;
        emit Approval(msg.sender, spender, amount);
        return true;
    }

    function transfer(address to, uint256 amount) external returns (bool) {
        _transfer(msg.sender, to, amount);
        return true;
    }

    function transferFrom(address from, address to, uint256 amount) external returns (bool) {
        uint256 allowed = allowance[from][msg.sender];
        if (allowed != type(uint256).max) {
            allowance[from][msg.sender] = allowed - amount;
        }
        _transfer(from, to, amount);
        return true;
    }

    function requestDeposit(uint256 assets) external nonReentrant {
        if (windDown) revert VaultWindingDown();
        if (assets == 0 || assets > type(uint128).max) revert InvalidAmount();
        if (pendingDeposits[msg.sender].amount != 0) revert ActiveRequest();
        if (!asset.transferFrom(msg.sender, address(this), assets)) revert TransferFailed();
        uint64 unlock = epoch + 1;
        pendingDeposits[msg.sender] = PendingRequest(uint128(assets), unlock);
        totalPendingDepositAssets += assets;
        emit DepositRequested(msg.sender, assets, unlock);
    }

    function claimDeposit() external nonReentrant returns (uint256 shares) {
        PendingRequest memory request = pendingDeposits[msg.sender];
        if (request.amount == 0 || epoch < request.unlockEpoch) revert NotReady();
        uint256 price = pricePerShareByEpoch[request.unlockEpoch];
        if (price == 0) revert NotReady();
        shares = uint256(request.amount) * 1e18 / price;
        if (shares == 0) revert InvalidAmount();
        delete pendingDeposits[msg.sender];
        totalPendingDepositAssets -= request.amount;
        reportedManagedAssets += request.amount;
        _mint(msg.sender, shares);
        emit DepositClaimed(msg.sender, request.amount, shares, request.unlockEpoch);
    }

    function requestRedemption(uint256 shares) external nonReentrant {
        if (shares == 0 || shares > type(uint128).max) revert InvalidAmount();
        if (pendingRedemptions[msg.sender].amount != 0) revert ActiveRequest();
        _transfer(msg.sender, address(this), shares);
        uint64 unlock = epoch + 1;
        pendingRedemptions[msg.sender] = PendingRequest(uint128(shares), unlock);
        emit RedemptionRequested(msg.sender, shares, unlock);
    }

    function claimRedemption() external nonReentrant returns (uint256 assets) {
        PendingRequest memory request = pendingRedemptions[msg.sender];
        if (request.amount == 0 || epoch < request.unlockEpoch) revert NotReady();
        uint256 price = pricePerShareByEpoch[request.unlockEpoch];
        if (price == 0) revert NotReady();
        assets = uint256(request.amount) * price / 1e18;
        if (_idleAssets() < assets) revert InsufficientIdleAssets();
        delete pendingRedemptions[msg.sender];
        _burn(address(this), request.amount);
        reportedManagedAssets = assets >= reportedManagedAssets ? 0 : reportedManagedAssets - assets;
        if (!asset.transfer(msg.sender, assets)) revert TransferFailed();
        emit RedemptionClaimed(msg.sender, request.amount, assets, request.unlockEpoch);
    }

    /// @notice Publish active assets excluding queued, unpriced deposits.
    function publishNav(uint256 managedAssets) external onlyNavReporter {
        uint256 nextPrice = totalSupply == 0 ? 1e18 : managedAssets * 1e18 / totalSupply;
        if (nextPrice == 0) revert InvalidAmount();
        if (epoch > 0) {
            uint256 previous = pricePerShareByEpoch[epoch];
            uint256 change = nextPrice > previous ? nextPrice - previous : previous - nextPrice;
            if (change * 10_000 > previous * maxNavChangeBps) revert NavOutsideBounds();
        }
        epoch += 1;
        pricePerShareByEpoch[epoch] = nextPrice;
        reportedManagedAssets = managedAssets;
        lastNavUpdate = uint64(block.timestamp);
        emit NavPublished(epoch, managedAssets, nextPrice);
    }

    function allocateToExecutor(uint256 assets) external onlyOperator nonReentrant {
        if (windDown) revert VaultWindingDown();
        if (assets == 0 || _idleAssets() < assets) revert InsufficientIdleAssets();
        if (!asset.transfer(executorBridge, assets)) revert TransferFailed();
        emit AllocatedToExecutor(assets);
    }

    function returnFromExecutor(uint256 assets) external onlyOperator nonReentrant {
        if (assets == 0) revert InvalidAmount();
        if (!asset.transferFrom(executorBridge, address(this), assets)) revert TransferFailed();
        emit ReturnedFromExecutor(assets);
    }

    function activateWindDown() external {
        if (msg.sender != guardian && msg.sender != owner) {
            if (block.timestamp <= uint256(lastNavUpdate) + staleAfter) revert Unauthorized();
        }
        windDown = true;
        emit WindDownActivated(msg.sender);
    }

    function setRoles(address operator_, address navReporter_, address guardian_, address executorBridge_) external onlyOwner {
        if (operator_ == address(0) || navReporter_ == address(0) || guardian_ == address(0) || executorBridge_ == address(0)) {
            revert InvalidAddress();
        }
        operator = operator_;
        navReporter = navReporter_;
        guardian = guardian_;
        executorBridge = executorBridge_;
        emit RolesUpdated(operator_, navReporter_, guardian_, executorBridge_);
    }

    function transferOwnership(address nextOwner) external onlyOwner {
        if (nextOwner == address(0)) revert InvalidAddress();
        owner = nextOwner;
    }

    function idleAssets() external view returns (uint256) {
        return _idleAssets();
    }

    function _idleAssets() internal view returns (uint256) {
        // Pending deposits remain refundable/unexposed until their share claim.
        // A non-standard asset that lies about balance is out of scope and must
        // not be used as the vault asset.
        (bool ok, bytes memory data) = address(asset).staticcall(
            abi.encodeWithSignature("balanceOf(address)", address(this))
        );
        if (!ok || data.length < 32) return 0;
        uint256 balance = abi.decode(data, (uint256));
        return balance > totalPendingDepositAssets ? balance - totalPendingDepositAssets : 0;
    }

    function _transfer(address from, address to, uint256 amount) internal {
        if (to == address(0)) revert InvalidAddress();
        balanceOf[from] -= amount;
        balanceOf[to] += amount;
        emit Transfer(from, to, amount);
    }

    function _mint(address to, uint256 amount) internal {
        totalSupply += amount;
        balanceOf[to] += amount;
        emit Transfer(address(0), to, amount);
    }

    function _burn(address from, uint256 amount) internal {
        balanceOf[from] -= amount;
        totalSupply -= amount;
        emit Transfer(from, address(0), amount);
    }
}
