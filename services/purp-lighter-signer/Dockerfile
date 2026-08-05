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
# Private-only service; readiness stays false until Robinhood-Lighter facts are verified.
CMD ["/bin/sh","-c","uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080}"]
