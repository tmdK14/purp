"""Venue adapters for live trading.

Each subpackage models one exchange's wire contract as precision-safe,
Decimal-only domain types. Floats are rejected at every public boundary so a
binary rounding artifact can never reach an order payload.
"""
