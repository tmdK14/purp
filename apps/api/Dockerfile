FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt psycopg[binary]
COPY app ./app
EXPOSE 8000
# Shell form so $PORT is expanded. Railway/Cloud hosts inject a random $PORT the
# container must bind; locally (docker-compose) it falls back to 8000.
CMD uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}
