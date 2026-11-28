# Backend image (API or worker).
#
#   docker build -f infrastructure/Dockerfile -t nightowl-backend backend
#   docker run --rm --env-file backend/.env -p 8000:8000 nightowl-backend
#
# The default command runs the API. Override it for a worker:
#   docker run --rm --env-file backend/.env nightowl-backend python -m app.worker --interval 15

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

RUN useradd --create-home --uid 10001 nightowl \
    && chown -R nightowl:nightowl /app
USER nightowl

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD curl -fsS http://127.0.0.1:8000/api/health || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
