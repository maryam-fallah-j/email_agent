FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

WORKDIR /app

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

COPY pyproject.toml README.md ./
RUN uv sync --no-dev --no-install-project

COPY main.py ./

CMD ["uv", "run", "--no-sync", "python", "main.py"]
