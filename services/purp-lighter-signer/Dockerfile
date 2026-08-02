# purp-lighter-signer — isolated private Lighter order signer (testnet-only, fail-closed)
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
ENV PURP_SIGNER_SERVICE_ID=purp-lighter-signer
# Private-only service; readiness stays false until Robinhood-Lighter facts are verified.
CMD ["/bin/sh","-c","uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080}"]
