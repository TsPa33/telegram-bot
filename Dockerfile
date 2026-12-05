FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /opt/bridge
COPY pyproject.toml .
COPY bridge_types bridge_types
COPY bridge_server bridge_server
COPY carpot_local carpot_local
RUN pip install --no-cache-dir '.[server]'
WORKDIR /
USER 65532:65532
CMD ["sh", "-c", "exec uvicorn bridge_server.main:create_app --factory --host 0.0.0.0 --port \"${PORT:-3000}\" --no-access-log"]
