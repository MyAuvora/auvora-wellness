# Auvora Wellness CRM

Production foundation for **Auvora Wellness CRM — Chiropractic & Physical Therapy Practice Management**. This repository is independent from the Auvora Fitness, Recovery, Microschool, and EPIC products.

## Architecture

- `frontend/`: React 18, TypeScript, Vite, React Router, and Clerk-compatible authentication
- `backend/`: FastAPI, SQLAlchemy 2, Alembic, PostgreSQL, and Clerk JWT verification
- `docker-compose.yml`: local PostgreSQL, migration-gated API, demo seed, and Vite development server

Tenant-owned rows carry `organization_id`. Request-scoped SQLAlchemy sessions enforce tenant reads and writes, and PostgreSQL row-level security provides the final database boundary. Schema migrations use a separate database role from the running application.

## Local development with Docker

```bash
cp .env.example .env
docker compose up --build
```

The stack starts PostgreSQL, applies Alembic migrations, grants the restricted runtime role access, seeds fictional Unwind Chiropractic & Wellness data, then starts the API and frontend.

- Frontend: `http://localhost:5173`
- API: `http://localhost:8000`
- Health: `http://localhost:8000/health`
- Liveness: `http://localhost:8000/health/live`
- Readiness: `http://localhost:8000/health/ready`

Stop the stack with `docker compose down`. Add `--volumes` only when you intentionally want to discard the local PostgreSQL data.

## Direct checks

```bash
cd backend
poetry install
poetry run ruff format --check .
poetry run ruff check .
poetry run mypy app
poetry run pytest
poetry run python -m compileall -q app tests scripts
poetry run pip-audit

cd ../frontend
npm ci
npm run lint
npm run typecheck
npm run build
```

## Authentication

Local development can use the fictional development identity headers implemented by the backend. Set `VITE_CLERK_PUBLISHABLE_KEY`, `CLERK_ISSUER`, and `CLERK_AUDIENCE` to exercise Clerk authentication. Development identities are automatically disabled in production.

## Database changes

Create and test Alembic migrations using the schema-owner connection. The running API must use the restricted `DATABASE_URL` role. PostgreSQL is required for RLS and resource-reservation exclusion-constraint verification; SQLite is only a fast unit-test fallback.

Do not store production credentials in repository files. Use environment variables or the deployment platform's secret store.

## Production operations

The API fails closed in production unless Clerk, PostgreSQL, HTTPS CORS, trusted
hosts, and separate migration/runtime database roles are configured. Requests
receive trace IDs and emit structured request logs without query strings.

PostgreSQL backup, checksum verification, restore-drill, monitoring, deployment,
rollback, and incident procedures are documented in
[`docs/operations.md`](docs/operations.md).
