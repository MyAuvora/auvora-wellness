FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    POETRY_VIRTUALENVS_IN_PROJECT=true

WORKDIR /app

RUN pip install --no-cache-dir poetry==1.8.5

COPY pyproject.toml poetry.lock ./
RUN poetry install --only main --no-root --no-interaction

FROM python:3.12-slim

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN groupadd --system auvora \
    && useradd --system --gid auvora --home-dir /app --shell /usr/sbin/nologin auvora

WORKDIR /app

COPY --from=builder /app/.venv ./.venv
COPY --chown=auvora:auvora alembic.ini ./
COPY --chown=auvora:auvora alembic ./alembic
COPY --chown=auvora:auvora app ./app
COPY --chown=auvora:auvora scripts ./scripts

USER auvora

EXPOSE 8000

CMD ["sh", "-c", "python -m scripts.migrate_and_grant && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --no-access-log"]
