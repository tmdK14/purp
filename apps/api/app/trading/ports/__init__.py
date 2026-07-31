"""Live-trading execution ports package.

Ports declare the boundary between the trading domain and the outside world.
The execution port in particular is *live-only*: there is no default, mock, or
simulated implementation. When no adapter is wired, callers must safe-stop
rather than silently pretend an order was placed (spec: forward execution must
fail safe).
"""
