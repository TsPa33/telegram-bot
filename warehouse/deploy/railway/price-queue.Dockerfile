# CarPot Price Engine queue (carpot.price-reference.v1). Root repository build context.
# Only the queue server: no Studio data, no parser, no network calls of its own. The Debian Price Worker pulls jobs.
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
# PRICE_QUEUE_DATABASE: postgresql://… (schema price_queue) or a SQLite path on a volume.
WORKDIR /app
RUN pip install --no-cache-dir fastapi==0.143.1 starlette==1.8.0 uvicorn==0.34.2 pydantic==2.11.4 "psycopg[binary]==3.2.9"
COPY price_engine/__init__.py price_engine/contract.py price_engine/job_queue.py price_engine/server.py price_engine/studio_hub.py ./price_engine/
RUN useradd --uid 10001 --create-home queue && mkdir -p /data && chown -R queue:queue /app /data
USER queue
# Tokens come only from the service variables: PRICE_CLIENT_TOKEN, PRICE_AUDIT_TOKEN, PRICE_WORKER_TOKEN, PRICE_SIGNING_KEY.
CMD ["sh", "-c", "exec uvicorn --factory price_engine.server:from_environment --host 0.0.0.0 --port ${PORT:-8080} --proxy-headers --no-server-header"]
