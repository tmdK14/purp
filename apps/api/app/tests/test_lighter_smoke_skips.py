"""CI-safe guard for the manual Lighter testnet smoke script (Plan 2).

This test never touches the network. It asserts the smoke script's env gate
skips safely (exit 0, prints SKIPPED) when the opt-in variables are unset, and
that the script's own source contains no state-changing or signing tokens. The
authenticated read PARSING is covered separately by the fixture-backed gateway
tests; this file only guards the safe-skip and read-only-boundary invariants.
"""
from __future__ import annotations

import importlib.util
import pathlib
import sys

import pytest

_SCRIPT = (
    pathlib.Path(__file__).resolve().parents[4]
    / "scripts"
    / "lighter_testnet_smoke.py"
)

# Tokens that would indicate a signing capability or a state-changing venue
# action. None may appear anywhere in the script's source.
_FORBIDDEN_TOKENS = (
    "SignerClient",
    "api_private_keys",
    "sendTx",
    "send_tx",
    "cancel",
    "sign_order",
)


def _load_module():
    name = "_lighter_smoke_under_test"
    spec = importlib.util.spec_from_file_location(name, _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Register before exec so dataclass annotation resolution can find the
    # module in sys.modules (required under ``from __future__ import annotations``).
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_script_exists() -> None:
    assert _SCRIPT.is_file()


def test_source_has_no_forbidden_tokens() -> None:
    source = _SCRIPT.read_text(encoding="utf-8")
    present = [token for token in _FORBIDDEN_TOKENS if token in source]
    assert present == [], f"forbidden tokens in smoke script: {present}"


def test_skips_safely_when_gate_unset(monkeypatch, capsys) -> None:
    module = _load_module()

    # Env gate fully unset: the script must skip before any network work.
    monkeypatch.delenv("PURP_LIGHTER_SMOKE", raising=False)
    monkeypatch.delenv("PURP_LIGHTER_SMOKE_ACCOUNT_INDEX", raising=False)
    monkeypatch.delenv("PURP_LIGHTER_SMOKE_READ_TOKEN", raising=False)

    # Defense in depth: constructing an HTTP client in the skip path is a bug.
    def _boom(*args, **kwargs):  # pragma: no cover - only fires on regression
        raise AssertionError("smoke skip path must not open an HTTP client")

    monkeypatch.setattr(module.httpx, "AsyncClient", _boom)

    exit_code = module.main()
    out = capsys.readouterr().out

    assert exit_code == 0
    assert "SKIPPED" in out


def test_skips_safely_when_account_index_missing(monkeypatch, capsys) -> None:
    module = _load_module()

    monkeypatch.setenv("PURP_LIGHTER_SMOKE", "1")
    monkeypatch.delenv("PURP_LIGHTER_SMOKE_ACCOUNT_INDEX", raising=False)
    monkeypatch.delenv("PURP_LIGHTER_SMOKE_READ_TOKEN", raising=False)

    def _boom(*args, **kwargs):  # pragma: no cover - only fires on regression
        raise AssertionError("smoke skip path must not open an HTTP client")

    monkeypatch.setattr(module.httpx, "AsyncClient", _boom)

    exit_code = module.main()
    out = capsys.readouterr().out

    assert exit_code == 0
    assert "SKIPPED" in out


@pytest.mark.parametrize("value", ["not-an-int", "12.5"])
def test_skips_safely_on_non_integer_index(monkeypatch, capsys, value) -> None:
    module = _load_module()

    monkeypatch.setenv("PURP_LIGHTER_SMOKE", "1")
    monkeypatch.setenv("PURP_LIGHTER_SMOKE_ACCOUNT_INDEX", value)
    monkeypatch.delenv("PURP_LIGHTER_SMOKE_READ_TOKEN", raising=False)

    def _boom(*args, **kwargs):  # pragma: no cover - only fires on regression
        raise AssertionError("smoke skip path must not open an HTTP client")

    monkeypatch.setattr(module.httpx, "AsyncClient", _boom)

    exit_code = module.main()
    out = capsys.readouterr().out

    assert exit_code == 0
    assert "SKIPPED" in out
