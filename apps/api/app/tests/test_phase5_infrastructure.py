import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[4]


def test_robinhood_chain_configuration_is_testnet_first_and_canonical():
    config = json.loads((ROOT / "contracts/robinhood-vaults/config/robinhood-chain.json").read_text())
    assert config["mainnet"]["chainId"] == 4663
    assert config["testnet"]["chainId"] == 46630
    assert config["mainnet"]["canonicalAsset"]["symbol"] == "USDG"
    assert config["testnet"]["canonicalAsset"]["address"] is None


def test_vault_contract_contains_queue_and_wind_down_guards():
    source = (ROOT / "contracts/robinhood-vaults/src/PurpQueuedVault.sol").read_text()
    assert "totalPendingDepositAssets" in source
    assert "pricePerShareByEpoch" in source
    assert "activateWindDown" in source
    assert "maxNavChangeBps" in source
    assert "allocateToExecutor" in source
    assert "UNAUDITED" in source
