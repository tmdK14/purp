"""Signer service entrypoint (Plan 3).

Builds the ``SignerService`` with fail-closed production defaults and (in the
deployed GCP boundary) serves it privately over mTLS. The default KMS is the
fail-closed ``UnavailableKmsPort`` — a signer with no configured Cloud KMS
cannot unwrap or sign. Production wiring (the mTLS server, the DB-backed
``StateProvider``, the real ``GcpKmsPort``, and the ``lighter.SignerClient``
factory constructed inside the short-lived child) is injected at deploy time via
environment configuration; this module never embeds a credential.
"""
from __future__ import annotations

import os

from app.kms import GcpKmsPort, KmsPort, UnavailableKmsPort
from app.main import SignerService, StateProvider
from app.venue_signer import VenueSigner


def build_kms() -> KmsPort:
    """Return the configured KMS port, or the fail-closed default."""
    key_name = os.environ.get("PURP_SIGNER_KMS_KEY")
    if not key_name:
        return UnavailableKmsPort()  # fail closed: no key configured -> cannot sign
    return GcpKmsPort(key_name)


def build_venue_signer() -> VenueSigner:
    base_url = os.environ.get("PURP_SIGNER_LIGHTER_URL", "")
    chain_id = int(os.environ.get("PURP_SIGNER_CHAIN_ID", "0"))

    def _factory(**kwargs):  # pragma: no cover - constructed only in the child, in prod
        import lighter  # imported lazily; only present in the signer image

        return lighter.SignerClient(
            url=kwargs["url"],
            account_index=kwargs["account_index"],
            api_private_keys=kwargs["api_private_keys"],
        )

    return VenueSigner(client_factory=_factory, base_url=base_url, chain_id=chain_id)


def build_service(state: StateProvider) -> SignerService:
    return SignerService(state=state, kms=build_kms(), venue_signer=build_venue_signer())


def main() -> int:  # pragma: no cover - the private mTLS server runs only in GCP
    raise SystemExit(
        "The signer runs behind a private mTLS server inside the GCP boundary. "
        "Wire the DB-backed StateProvider and the internal-LB/mTLS transport at "
        "deploy time (see docs/live-trading/plan3-gcp-deployment.md). No public "
        "ingress; no credential is embedded here."
    )


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
