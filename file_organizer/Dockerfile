FROM python:3.12.11-slim
WORKDIR /app
RUN pip install --no-cache-dir uv==0.10.7
COPY pyproject.toml uv.lock ./
COPY file_organizer/pyproject.toml file_organizer/pyproject.toml
COPY elastic-mcp/pyproject.toml elastic-mcp/pyproject.toml
COPY file_organizer/README.md file_organizer/README.md
COPY file_organizer/src file_organizer/src
RUN uv sync --frozen --no-dev --package lab1-file-organizer
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
ENTRYPOINT ["file-organizer"]
