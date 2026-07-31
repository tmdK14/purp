"""V1 execution seam: no simulation, no live adapter yet (Plan 1 state).

Forward paper and shadow execution were removed by Plan 1 of the live-trading
program. This package now holds only:

- ``interface`` -- the execution contract; ``adapter_for`` refuses every mode
  with ``EXECUTION_DISABLED`` until Plan 2 wires the live-only port
  (``app.trading.ports.execution``);
- ``model`` -- pre-trade market-impact estimation used by risk validation
  (fill synthesis was deleted with the simulated adapters).

The release gate ``app/tests/trading/test_no_simulation_runtime.py`` enforces
that no simulated adapter is importable and that unavailable execution fails
safely with a typed error instead of falling back to simulation.
"""
