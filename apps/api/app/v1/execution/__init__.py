"""Simulated execution for V1 paper and shadow vaults.

There is deliberately no real-venue adapter in this package, and the absence is
enforced rather than merely observed: ``test_phase3_execution_adapter`` walks
every module here -- sub-packages included, which is exactly where a scan that
read only this directory would have missed one -- for a symbol matching a live
or real execution adapter, and ``adapter_for`` serves an allowlist of two
simulated modes with no fallthrough.
"""
