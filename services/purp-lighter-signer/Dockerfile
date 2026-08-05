# purp-lighter-signer — isolated private Lighter order signer (testnet-only, fail-closed)
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
# Build provenance attestation (fail-closed placeholder when built from a raw
# checkout; real values injected into the deployment archive by
# scripts/make_build_attestation.py). Reported sanitized via /readiness.
COPY build_info.json .
ENV PURP_SIGNER_SERVICE_ID=purp-lighter-signer
# Durable API-key custody (optional, testnet-only, fail-closed): when
# PURP_SIGNER_DURABLE_CUSTODY=true, this SIGNER-ONLY service must have a persistent
# volume mounted at the path given by PURP_SIGNER_CUSTODY_DIR (recommend
# /data/custody) and the 32-byte master KEK provisioned as PURP_SIGNER_MASTER_KEK.
# The mount MUST live OUTSIDE /app so it never alters the app/ tree hash that
# /readiness attests (build_tree_match). No VOLUME is declared here on purpose:
# the volume is provisioned + mounted by Railway (see railway.toml), not baked
# into the image. Envelope details + recovery: docs/live-trading/signer-custody-runbook.md.
# Private-only service; readiness stays false until Robinhood-Lighter facts are verified.
CMD ["/bin/sh","-c","uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080}"]
