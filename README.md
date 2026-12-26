# King Heavy Equipment portal

Team portal for contacts, leads, the website chat (also over Facebook Messenger) and its flow editor,
and bulk email and texts.

Built so far: the skeleton and stage a (sign-in, settings, contacts, the Towbook CSV/Excel import
and an import by Towbook sign-in, off by default), on test data only. Nothing is deployed. `docs/PROGRESS.md` says what is tested and what is
not, `docs/OPEN.md` what is waiting.

## Run it locally
Needs Linux or WSL2 with Docker, and [uv](https://docs.astral.sh/uv/) 0.14.0.

```bash
uv sync --locked
docker run -d --name portal-pg -e POSTGRES_USER=portal -e POSTGRES_PASSWORD=dev -e POSTGRES_DB=portal \
  -p 127.0.0.1:5432:5432 -v portal-pg18:/var/lib/postgresql postgres:18.7-trixie
printf 'DATABASE_URL=postgresql://portal:dev@127.0.0.1:5432/portal\nDJANGO_SECRET_KEY=local-only\nPROVIDER_SMS=fake\nPROVIDER_EMAIL=fake\nFORCE_TEST_MODE=1\n' > .env.local
uv run python -c 'from cryptography.fernet import Fernet; print("FIELD_ENCRYPTION_KEYS=" + Fernet.generate_key().decode())' >> .env.local
export UV_ENV_FILE=.env.local
uv run python manage.py migrate
uv run python manage.py createcachetable
uv run python manage.py createsuperuser
uv run python manage.py runserver
```

In two more terminals, each after `export UV_ENV_FILE=.env.local`, start the background workers (lead
alerts and the import need them):

```bash
uv run python manage.py procrastinate worker --name=rt --queues=alerts,default --concurrency=4
uv run python manage.py procrastinate worker --name=bulk --queues=bulk --concurrency=1
```

Open <http://localhost:8000/admin/> and sign in with the address and password given to
`createsuperuser`. You are asked for the password again and then to set up an authenticator app ("Skip for now" passes it).

Nothing can be sent from a laptop set up this way: both providers are fake and test mode is forced.
Use made-up data only; spreadsheets for the import are in `tests/db/fixtures/imports/`.

Tests, containers, releases and backups: `docs/RUNBOOK.md`.
