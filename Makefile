.PHONY: dev down backend-check frontend-check check

dev:
	docker compose up --build

down:
	docker compose down

backend-check:
	cd backend && poetry run ruff check . && poetry run mypy app && poetry run pytest

frontend-check:
	cd frontend && npm run lint && npm run typecheck && npm run build

check: backend-check frontend-check
