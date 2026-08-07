# Emergency gateway — the ONLY externally reachable emergency surface. Holds no
# credentials, signs nothing. Exposes only halt / revoke / incident / exposure.
FROM python:3.12-slim
RUN useradd --create-home --uid 10003 gateway
WORKDIR /srv/emergency-gateway
COPY services/emergency-gateway/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY services/emergency-gateway/ ./
USER gateway
ENTRYPOINT ["python", "-m", "app.entrypoint"]
