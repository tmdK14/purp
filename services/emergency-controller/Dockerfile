# Emergency controller — private GCP Confidential VM, no public ingress.
# Operates independently of the public API and normal workers.
FROM python:3.12-slim
RUN useradd --create-home --uid 10002 emergency
WORKDIR /srv/emergency-controller
# requirements.txt references `-e ../../packages/purp_trading_core`, which from
# WORKDIR /srv/emergency-controller resolves to /packages -- so copy it there
# (matching Dockerfile.api's convention). Copying to /srv/packages made the
# editable install unresolvable and the image unbuildable.
COPY packages/purp_trading_core /packages/purp_trading_core
COPY services/emergency-controller/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY services/emergency-controller/ ./
USER emergency
ENTRYPOINT ["python", "-m", "app.entrypoint"]
