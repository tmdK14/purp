"""Emergency controller entrypoint (Plan 3).

Constructs the health quorum + emergency exit loop and (in the deployed GCP
boundary) runs the controller loop, operating independently of the public API
and normal workers. It reaches the signer and Lighter reads over mTLS/private
networking wired at deploy time; it holds no credential and signs nothing.
"""
from __future__ import annotations

from app.health_quorum import HealthQuorum
from app.runner import plan_next_exit  # noqa: F401  (loop step)


def build_quorum(path_groups: dict[str, str]) -> HealthQuorum:
    return HealthQuorum(grace_seconds=45.0, path_groups=path_groups)


def main() -> int:  # pragma: no cover - runs only in the GCP boundary
    raise SystemExit(
        "The emergency controller runs privately (GCP Confidential VM, no public "
        "ingress). Wire the signer mTLS client, Lighter reads, DB session, and "
        "the restart-safe loop at deploy time (see plan3-gcp-deployment.md)."
    )


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
