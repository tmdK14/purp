"""Seed resolution tests — a bad seed file must never take the API down."""
from __future__ import annotations

from pathlib import Path

from app.config import Settings, resolve_seed_path

REPO_ROOT = Path(__file__).resolve().parents[4]
RESEARCH_SEEDS = "app/data/vault_seeds.txt"


def test_seed_path_does_not_assume_repo_depth():
    """The container copies `app` under WORKDIR, so config.py lands at
    /app/app/config.py with only three parents. Indexing a fixed level raised
    IndexError there, and the wallet loop logs and swallows exceptions — so the
    only symptom was a cohort that silently never seeded. Depth must not matter."""
    resolved = resolve_seed_path("app/data/vault_seeds.txt", Path("/app/app/config.py"))
    assert resolved.name == "vault_seeds.txt"


def test_seed_path_finds_the_file_in_the_container_layout(tmp_path):
    workdir = tmp_path / "app"
    (workdir / "app" / "data").mkdir(parents=True)
    seed = workdir / "app" / "data" / "vault_seeds.txt"
    seed.write_text("0x" + "1" * 40 + "\n", encoding="utf-8")
    here = workdir / "app" / "config.py"
    assert resolve_seed_path("app/data/vault_seeds.txt", here) == seed


def test_seed_path_finds_the_file_from_a_repo_checkout(tmp_path):
    repo = tmp_path / "repo"
    (repo / "apps" / "api" / "app" / "data").mkdir(parents=True)
    seed = repo / "apps" / "api" / "app" / "data" / "vault_seeds.txt"
    seed.write_text("0x" + "2" * 40 + "\n", encoding="utf-8")
    here = repo / "apps" / "api" / "app" / "config.py"
    assert resolve_seed_path("app/data/vault_seeds.txt", here) == seed


def test_an_absolute_seed_path_is_used_as_given(tmp_path):
    seed = tmp_path / "seeds.txt"
    seed.write_text("0x" + "3" * 40 + "\n", encoding="utf-8")
    assert resolve_seed_path(str(seed), Path("/app/app/config.py")) == seed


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
