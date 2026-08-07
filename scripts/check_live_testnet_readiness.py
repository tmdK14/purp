"""Thin delegating shim onto the canonical live-testnet readiness probe.

The canonical implementation lives at
``apps/api/scripts/check_live_testnet_readiness.py`` so it ships INSIDE the API
container image (deployed as ``/app/scripts/check_live_testnet_readiness.py``,
where it can recompute the deployed artifact tree and read ``build_info.json``).

This repo-root module keeps the historical entrypoint working -- ``python
scripts/check_live_testnet_readiness.py`` and ``import
check_live_testnet_readiness`` -- by loading the canonical module by path and
re-exporting its public names (``main``, ``run_readiness``, ``ReadinessConfig``,
``Check``, ...). Tests import the canonical module directly so monkeypatching
targets the real implementation.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_IMPL_PATH = (
    Path(__file__).resolve().parents[1]
    / "apps"
    / "api"
    / "scripts"
    / "check_live_testnet_readiness.py"
)

_spec = importlib.util.spec_from_file_location(
    "check_live_testnet_readiness_impl", _IMPL_PATH
)
if _spec is None or _spec.loader is None:  # pragma: no cover - defensive
    raise ImportError(f"cannot load readiness implementation at {_IMPL_PATH}")
_impl = importlib.util.module_from_spec(_spec)
# Register before exec so dataclasses defined under ``from __future__ import
# annotations`` can resolve their own module namespace during class creation.
sys.modules[_spec.name] = _impl
_spec.loader.exec_module(_impl)

# Re-export every public name so ``from check_live_testnet_readiness import X``
# and attribute access behave exactly like the canonical module.
globals().update({k: v for k, v in vars(_impl).items() if not k.startswith("__")})


if __name__ == "__main__":
    raise SystemExit(_impl.main(sys.argv[1:]))
