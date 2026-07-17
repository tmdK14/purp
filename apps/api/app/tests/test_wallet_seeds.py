"""Seed resolution tests — a bad seed file must never take the API down."""
from __future__ import annotations

from pathlib import Path

from app.config import Settings

REPO_ROOT = Path(__file__).resolve().parents[4]
RESEARCH_SEEDS = "app/data/vault_seeds.txt"


def _seeds(monkeypatch, **env) -> list[str]:
    monkeypatch.setenv("PURP_WALLET_SEED_ADDRESSES", env.get("addresses", ""))
    monkeypatch.setenv("PURP_WALLET_SEED_FILE", env.get("file", ""))
    return Settings().wallet_seed_list


def test_no_configuration_yields_no_seeds(monkeypatch):
    assert _seeds(monkeypatch) == []


def test_env_addresses_still_load_without_a_file(monkeypatch):
    seeds = _seeds(monkeypatch, addresses="0xAAA1,0xbbb2")
    assert seeds == ["0xaaa1", "0xbbb2"]


def test_seed_file_is_read_and_comments_stripped(monkeypatch, tmp_path):
    path = tmp_path / "seeds.txt"
    path.write_text(
        "# generated header\n"
        "0x1111111111111111111111111111111111111111\n"
        "0x2222222222222222222222222222222222222222  # trailing note\n"
        "\n",
        encoding="utf-8",
    )
    seeds = _seeds(monkeypatch, file=str(path))
    assert seeds == [
        "0x1111111111111111111111111111111111111111",
        "0x2222222222222222222222222222222222222222",
    ]


def test_env_and_file_merge_with_duplicates_collapsed(monkeypatch, tmp_path):
    path = tmp_path / "seeds.txt"
    path.write_text("0xAAA1\n0xccc3\n", encoding="utf-8")
    seeds = _seeds(monkeypatch, addresses="0xaaa1,0xbbb2", file=str(path))
    assert seeds == ["0xaaa1", "0xbbb2", "0xccc3"]


def test_a_missing_seed_file_degrades_to_the_env_addresses(monkeypatch, tmp_path):
    # Losing the file must not crash-loop the API; a zero-wallet pass is visible
    # in the job result instead.
    seeds = _seeds(monkeypatch, addresses="0xaaa1", file=str(tmp_path / "absent.txt"))
    assert seeds == ["0xaaa1"]


def test_relative_seed_file_resolves_from_the_repository_root(monkeypatch):
    seeds = _seeds(monkeypatch, file=RESEARCH_SEEDS)
    assert len(seeds) > 50


def test_the_research_seed_file_passes_the_job_address_filter(monkeypatch):
    # _seed_wallets silently skips anything failing this, so a formatting slip in
    # the generated file would look like an empty cohort rather than an error.
    seeds = _seeds(monkeypatch, file=RESEARCH_SEEDS)
    assert all(address.startswith("0x") and len(address) == 42 for address in seeds)
    assert len(set(seeds)) == len(seeds)


def test_the_research_seed_file_excludes_the_market_making_accounts(monkeypatch):
    import csv

    with (REPO_ROOT / "research/hyperliquid_wallets/top100.csv").open(encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    hft = {
        row["address"].strip().lower() for row in rows
        if (row.get("style_proxy") or "").startswith("high-frequency/scalping")
    }
    assert hft, "expected the ranked set to contain market makers"
    assert not (hft & set(_seeds(monkeypatch, file=RESEARCH_SEEDS)))
