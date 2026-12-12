# Build context: catalogue/ (Railway rootDirectory=/catalogue, dockerfilePath=research_mcp/Dockerfile)
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY research_mcp/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt && useradd -r -u 10001 mcp
COPY research_mcp/__init__.py research_mcp/server.py ./research_mcp/
COPY oracle_research/__init__.py oracle_research/manifest.py ./oracle_research/
USER mcp
EXPOSE 8080
CMD ["sh", "-c", "exec uvicorn research_mcp.server:app --host 0.0.0.0 --port ${PORT:-8080} --no-access-log --proxy-headers"]
