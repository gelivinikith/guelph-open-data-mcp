# Public HTTP deployment of the Guelph Open Data MCP server (MCP endpoint at /mcp).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    GUELPH_POLICE_DATA=/app/data/guelph_police_calls_2014_2025.parquet

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir .
COPY data ./data

RUN useradd --create-home app && chown -R app /app
USER app

EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request,os; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/healthz')"
CMD ["guelph-open-data-mcp-http"]
