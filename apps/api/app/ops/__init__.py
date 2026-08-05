"""Operational integrity helpers (build provenance, artifact hashing, health).

Nothing in this package may read or emit secret material. Every value produced
here is safe to expose on an unauthenticated, sanitized health surface.
"""
