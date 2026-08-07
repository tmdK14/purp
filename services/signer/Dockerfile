# Isolated signer — deployed to a GCP Confidential VM in a private VPC with NO
# external IP. This image is NEVER the public API image. It is the only image
# that carries the Lighter signing SDK and can reach Cloud KMS.
FROM python:3.12-slim
RUN useradd --create-home --uid 10001 signer
WORKDIR /srv/signer
COPY packages/purp_trading_core /srv/packages/purp_trading_core
COPY services/signer/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY services/signer/ ./
# Harden: non-root, no core dumps (also enforced per-request in child.py).
USER signer
ENV PYTHONFAULTHANDLER=0
# The service is invoked privately (mTLS, internal LB); no public port is exposed.
ENTRYPOINT ["python", "-m", "app.entrypoint"]
