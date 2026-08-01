# Emergency controller — private GCP Confidential VM, no public ingress.
# Operates independently of the public API and normal workers.
FROM python:3.12-slim
RUN useradd --create-home --uid 10002 emergency
WORKDIR /srv/emergency-controller
COPY packages/purp_trading_core /srv/packages/purp_trading_core
COPY services/emergency-controller/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY services/emergency-controller/ ./
USER emergency
ENTRYPOINT ["python", "-m", "app.entrypoint"]
