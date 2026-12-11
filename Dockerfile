FROM ghcr.io/astral-sh/uv:0.13.10 AS uv
FROM python:3.14-slim

COPY --from=uv /uv /uvx /bin/

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /app

COPY pyproject.toml uv.lock ./
COPY README.md ./
COPY src ./src

RUN uv sync --frozen --no-dev --no-cache \
    && groupadd --system --gid 10001 crawler \
    && useradd --system --uid 10001 --gid crawler --create-home crawler

ENV PATH="/app/.venv/bin:${PATH}"

USER 10001:10001

ENTRYPOINT ["python", "-m", "crawler"]
