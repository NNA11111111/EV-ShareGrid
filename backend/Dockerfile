FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

COPY backend/requirements.txt /tmp/requirements.txt
RUN python -m pip install --no-cache-dir -r /tmp/requirements.txt
RUN groupadd -g 10001 app && useradd -m -u 10001 -g app app

COPY backend /app/backend
COPY ai_engine/*.py /app/ai_engine/
COPY database/migrations /app/database/migrations
COPY --chown=app:app data /app/data
COPY scripts /app/scripts
COPY docs/dataofanh /app/docs/dataofanh

ENV FORWARDED_ALLOW_IPS=127.0.0.1
USER 10001:10001

EXPOSE 8000
CMD ["sh", "-c", "exec python -m uvicorn backend.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips \"$FORWARDED_ALLOW_IPS\""]
