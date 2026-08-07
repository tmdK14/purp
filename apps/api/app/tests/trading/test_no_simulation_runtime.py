"""Release gate: no forward simulation exists in the runtime (Plan 1 Task 5).

Replaces the old simulation-only gates (``test_phase3_execution_adapter``'s
"no live adapter may exist" assertion and the paper-balance runtime tests)
with the inverse guarantee required by the approved design:

- no paper or shadow execution adapter is importable;
- the execution seam refuses every mode with a typed error instead of
  falling back to simulation;
- forbidden simulation symbols do not appear in runtime source;
- live-trading code never imports the isolated historical-backtest namespace;
- the live execution port raises ``ExecutionUnavailable`` when no adapter is
  registered — it never instantiates a mock.
"""
from __future__ import annotations

import importlib
import pathlib
import re

import pytest

APP_ROOT = pathlib.Path(__file__).resolve().parents[2]  # apps/api/app

# Source patterns that must not appear anywhere in runtime code. Historical
# backtesting (services/route_testing.py) and the test tree are excluded.
FORBIDDEN_PATTERNS: tuple[str, ...] = (
    r"\bPaperExecutionAdapter\b",
    r"\bShadowExecutionAdapter\b",
    r"\bSIMULATED_MODES\b",
    r"\bpaper_engine\b",
    r"\bsimulate_fill\b",
    r"\bfallback_to_simulation\b",
    r"\bforward_paper\b",
)

# Files that are allowed to mention the forbidden names:
#  - the historical backtester namespace (kept by design);
#  - this test file and the test tree;
#  - the archival guard, which names archived paper models to freeze them.
ALLOWED_RELATIVE = (
    "services/route_testing.py",
    "tests/",
    "trading/models/immutability.py",
)


def _runtime_python_files() -> list[pathlib.Path]:
    files = []
    for path in APP_ROOT.rglob("*.py"):
        rel = path.relative_to(APP_ROOT).as_posix()
        if rel.startswith("tests/"):
            continue
        if any(rel.startswith(allowed) or rel == allowed for allowed in ALLOWED_RELATIVE):
            continue
        files.append(path)
    return files


@pytest.mark.parametrize("pattern", FORBIDDEN_PATTERNS)
def test_no_forbidden_simulation_symbols_in_runtime(pattern: str) -> None:
    regex = re.compile(pattern)
    offenders: list[str] = []
    for path in _runtime_python_files():
        text = path.read_text(encoding="utf-8", errors="ignore")
        if regex.search(text):
            offenders.append(path.relative_to(APP_ROOT).as_posix())
    assert offenders == [], (
        f"forbidden simulation pattern {pattern!r} found in runtime files: {offenders}"
    )


def test_paper_and_shadow_adapters_are_not_importable() -> None:
    for module in ("app.v1.execution.paper", "app.v1.execution.shadow"):
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(module)


def test_paper_engine_module_is_gone() -> None:
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("app.jobs.paper_engine")


def test_execution_seam_refuses_every_mode() -> None:
    """``adapter_for`` must refuse all modes with EXECUTION_DISABLED.

    No mode resolves to a simulated adapter, and no mode silently falls
    through to a default. (The live adapter arrives in Plan 2 behind the
    live-only port, not through this seam's old allowlist.)
    """
    from app.v1.errors import V1Error
    from app.v1.execution.interface import adapter_for
    from app.v1.models import Vault

    for mode in ("paper", "shadow", "restricted_live", "live", "", "anything"):
        vault = Vault(agent_id=1, name="t", mode=mode)
        with pytest.raises(V1Error) as excinfo:
            adapter_for(None, vault)
        assert excinfo.value.code.value == "EXECUTION_DISABLED"


def test_live_port_without_adapter_raises_execution_unavailable() -> None:
    from app.trading.ports.execution import ExecutionUnavailable, require_port

    with pytest.raises(ExecutionUnavailable):
        require_port(None)


def test_live_code_does_not_import_backtest_namespace() -> None:
    """The isolated backtest namespace must be unreachable from live code.

    ``services/route_testing.py`` is the designated historical-backtest
    module. Live-trading packages (``app.trading``) and the execution seam
    must never import it.
    """
    regex = re.compile(r"route_testing")
    offenders: list[str] = []
    for sub in ("trading", "v1/execution"):
        for path in (APP_ROOT / sub).rglob("*.py"):
            if regex.search(path.read_text(encoding="utf-8", errors="ignore")):
                offenders.append(path.relative_to(APP_ROOT).as_posix())
    assert offenders == [], f"live code imports backtest namespace: {offenders}"


def test_system_b_execution_routes_are_unmounted() -> None:
    """The legacy System B execution control plane must be unreachable.

    ``app/api/routes_execution.py`` (venue accounts with env-var credential
    references, execution plans/intents, legacy reconcile) is frozen donor
    code for Plan 2. Until the isolated live stack ships, none of its routes
    may be mounted on the public API.
    """
    from app.main import app

    mounted = {route.path for route in app.routes if hasattr(route, "path")}
    execution_routes = {path for path in mounted if path.startswith("/execution")}
    assert execution_routes == set(), (
        f"legacy System B execution routes are publicly mounted: {sorted(execution_routes)}"
    )


def test_simulation_config_flags_are_removed() -> None:
    """The deprecated simulation flags are gone from active configuration."""
    from app.config import Settings

    removed = (
        "paper_trading_enabled",
        "shadow_mode_enabled",
        "paper_deposits_enabled",
        "paper_withdrawals_enabled",
        "v1_paper_initial_balance",
        "allow_mock_fallback",
    )
    fields = set(Settings.model_fields)
    still_present = [name for name in removed if name in fields]
    assert still_present == [], (
        f"deprecated simulation flags still in active configuration: {still_present}"
    )
