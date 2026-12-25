# Runbook

## Run it on a laptop (Linux or WSL2 with Docker)
```bash
uv sync --locked
docker run -d --name portal-pg -e POSTGRES_USER=portal -e POSTGRES_PASSWORD=dev -e POSTGRES_DB=portal \
  -p 127.0.0.1:5432:5432 -v portal-pg18:/var/lib/postgresql postgres:18.7-trixie
printf 'DATABASE_URL=postgresql://portal:dev@127.0.0.1:5432/portal\nDJANGO_SECRET_KEY=local-only\nPROVIDER_SMS=fake\nPROVIDER_EMAIL=fake\nFORCE_TEST_MODE=1\n' > .env.local
export UV_ENV_FILE=.env.local
uv run python manage.py migrate
uv run python manage.py createsuperuser
uv run python manage.py runserver
```

## Tests and checks (what CI runs)
```bash
export DATABASE_URL=postgresql://portal:dev@127.0.0.1:5432/portal
uv run ruff format --check . && uv run ruff check . && uv run lint-imports
uv run python manage.py makemigrations --check --dry-run
uv run pytest -m "not browser"
```

## Deploy, rollback, restore drill
Not built yet: tasks A10 (deploy and rollback), A11 (backups) and A12 (rebuild drill).
