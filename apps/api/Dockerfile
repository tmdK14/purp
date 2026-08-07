FROM python:3.12-slim
WORKDIR /app

# Venue signer SDKs are deliberately NOT installed here. That is a control, not
# an oversight: an image without them cannot sign an order even if every feature
# flag were somehow enabled. The API serves requests; Dockerfile.worker is the
# image that reaches a venue.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt psycopg[binary]
COPY app ./app
# Migrations run at boot (see app/database.py:migrate), so the revision scripts
# must ship in the image — without these the container starts against an
# unmigrated database.
COPY alembic.ini .
COPY alembic ./alembic
# Standalone in-Railway migration verification tool (also usable via railway ssh):
COPY scripts ./scripts
# Build provenance + no-paper attestation. The committed file is a fail-closed
# placeholder (all nulls); scripts/make_build_attestation.py writes the real one
# into the deployment archive so the deployed readiness gate can verify the
# artifact. A placeholder build fails build_provenance/no_paper by design.
COPY build_info.json .
COPY start.py .
# start_worker.py also ships here so a worker service can run the exact committed
# worker command (`python start_worker.py`) from this image. Railway's builder in
# this project always builds the default Dockerfile, so the separate
# Dockerfile.worker cannot be selected; the API never runs this launcher. The
# worker loops it starts are the same ones already imported by app.main, so no
# extra dependencies are required. Venue signer SDKs remain absent, which keeps
# a paper-only worker structurally unable to sign a live order.
COPY start_worker.py .
EXPOSE 8000
# Launcher reads $PORT in Python (no shell expansion needed), so it works on
# Railway/Render/etc. and locally (falls back to 8000).
CMD ["python", "start.py"]
