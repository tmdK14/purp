"""Plan 5 versioned live-agent HTTP surface (``/v1/live``).

Exposes the Plan 3/Plan 4 domain services over authenticated, owner-scoped HTTP
with strict command/query separation, stable typed error codes, projection
schemas (never ORM models), and HTTP idempotency reconciled with each domain
service's authoritative internal key. The browser never receives signer/KMS/
provider secrets, fencing tokens, or raw venue payloads.
"""
