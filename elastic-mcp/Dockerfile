FROM python:3.12.11-slim
WORKDIR /app
RUN pip install --no-cache-dir uv==0.10.7
COPY pyproject.toml uv.lock ./
COPY file_organizer/pyproject.toml file_organizer/pyproject.toml
COPY elastic-mcp/pyproject.toml elastic-mcp/pyproject.toml
COPY elastic-mcp/README.md elastic-mcp/README.md
COPY elastic-mcp/src elastic-mcp/src
RUN uv sync --frozen --no-dev --package excerpts-elastic-mcp
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 MCP_HOST=0.0.0.0
USER 10001:10001
EXPOSE 8000
CMD ["elastic-mcp"]
