FROM ghcr.io/astral-sh/uv:python3.12-trixie-slim

WORKDIR /app

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY main.py webhook_receiver.py email_models.py spam_workflow.py prompts.py review_service.py review_app.py email_review.html ./
COPY database.py email_repository.py rag_models.py rag_service.py email_knowledge.html ./
COPY cloud_app.py cloud_ingestion.py ./

ENV APP_BIND_HOST=0.0.0.0

CMD ["uv", "run", "--no-sync", "python", "cloud_app.py"]
