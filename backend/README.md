# Auvora Wellness CRM — Backend

FastAPI service for Auvora Wellness CRM (Spa & Recovery Studio Management).

## Local development

```bash
poetry install
poetry run alembic upgrade head
poetry run uvicorn app.main:app --reload --port 8000
```

`DATABASE_URL` selects the database. PostgreSQL is required for tenant row-level
security; SQLite is supported only for fast unit tests.

## Checks

```bash
poetry run ruff check .
poetry run mypy app
poetry run pytest
```

## Tenant isolation

Every location-owned table carries `organization_id`. Requests resolve an
organization from the caller's Clerk organization claim, open a request-scoped
session bound to that organization, and PostgreSQL row-level security enforces
the same boundary in the database. Server-side role checks gate every route;
hidden UI controls are never treated as security.
