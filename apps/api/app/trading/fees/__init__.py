"""Fees & accounting (Plan 4): the 20 USDG creation-fee saga, the append-only
per-agent accounting ledger, high-water-mark performance-fee accounting (via the
pure ``purp_trading_core.fees`` core), and collection-safety evaluation.

No real fee collection is performed: there is no approved collection mechanism,
so every performance-fee obligation is recorded and held as ``ACCRUED_UNPAID``.
No arbitrary collateral transfer and no withdrawal-through-signer is added."""
