FROM ghcr.io/astral-sh/uv:python3.12-trixie-slim

WORKDIR /app

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY app ./app
COPY scripts/inbox_import.py scripts/__init__.py ./scripts/

ENV APP_BIND_HOST=0.0.0.0

CMD ["uv", "run", "--no-sync", "python", "-m", "app.api.cloud"]
