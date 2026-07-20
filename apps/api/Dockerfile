FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt psycopg[binary]
COPY app ./app
# Migrations run at boot (see app/database.py:migrate), so the revision scripts
# must ship in the image — without these the container starts against an
# unmigrated database.
COPY alembic.ini .
COPY alembic ./alembic
COPY start.py .
EXPOSE 8000
# Launcher reads $PORT in Python (no shell expansion needed), so it works on
# Railway/Render/etc. and locally (falls back to 8000).
CMD ["python", "start.py"]
