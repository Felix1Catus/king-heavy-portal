# Runbook

## Run it on a laptop (Linux or WSL2 with Docker)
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
# Background jobs, each in its own terminal (with UV_ENV_FILE set):
uv run python manage.py procrastinate worker --name=rt --queues=alerts,default --concurrency=4
uv run python manage.py procrastinate worker --name=bulk --queues=bulk --concurrency=1
```
`/healthz/web` says whether the web process reaches the database; `/healthz` also wants a heartbeat
from both workers in the last 3 minutes.

## People and sign-in
- The owner is the superuser made with `createsuperuser`. Everyone else is added by the owner or an
  Admin under Users, with one of the roles Admin, Manager or Staff.
- The owner, Admins and Managers set up an authenticator app at their first sign-in; the page also
  gives recovery codes to keep.
- Lost phone: the owner deletes that person's entry under Authenticators. If the owner has lost both
  the phone and the codes, on the server:
  `manage.py shell -c "from allauth.mfa.models import Authenticator as A; A.objects.filter(user__email='owner@example.com').delete()"`
- Forgotten password: "Forgot your password?" on the sign-in page, once mail is live (below). Until
  then, on the server: `manage.py changepassword someone@example.com`.

## Mail
Password reset, error mail and notes to the owner are Django mail. All of it passes the test list:
while test mode is on, only listed addresses receive anything, team members included. With
`PROVIDER_EMAIL=fake` nothing leaves at all. Alerts and campaigns are not sent this way.

To turn live mail on (needs the Postmark account and DNS access, errands X2 and X3):
1. In Postmark add the sending domain and publish the DKIM TXT record and the Return-Path CNAME it
   shows. The Return-Path record is what makes SPF pass for the domain.
2. In the portal save the server token under Provider keys, and set "alerts sender email" under
   Settings to an address of that domain.
3. Put the team's addresses on the test list, those in `ADMIN_EMAILS` included.
4. In `app.env` set `PROVIDER_EMAIL=live` and `ADMIN_EMAILS=`, then restart `web`, `worker` and
   `worker-bulk`.
5. Ask for a password reset for a listed person and check in the received message's headers that
   `spf=pass` and `dkim=pass`.

## Provider keys
Admins save the Twilio, Postmark, Turnstile and website-form keys under Provider keys. A saved key
is never shown again. In the database each is encrypted with `FIELD_ENCRYPTION_KEYS`, which is kept
apart from the backups, with a copy offline. Without it the saved keys cannot be read: they would
have to be typed in again.

To change the encryption key:
1. Make one: `uv run python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'`.
2. Write it before the old one in `FIELD_ENCRYPTION_KEYS` (the `field_keys` secret file), with a comma
   between them, and restart `web`, `worker` and `worker-bulk`.
3. `manage.py rotate_secrets`. It re-encrypts all keys or, on an error, none.
4. Take the old key out and restart again. Keep it with the offline copy for as long as a backup made
   before step 3 is kept, or that backup's provider keys cannot be read after a restore.

## Tests and checks (what CI runs)
```bash
export DATABASE_URL=postgresql://portal:dev@127.0.0.1:5432/portal
uv run ruff format --check . && uv run ruff check . && uv run lint-imports
uv run python manage.py makemigrations --check --dry-run
uv run pytest -m "not browser"
uv run playwright install --with-deps chromium webkit   # once
DJANGO_ALLOW_ASYNC_UNSAFE=true uv run pytest -m browser --browser chromium --browser webkit
```
Where Playwright's own Chromium cannot be installed, set `PW_CHROMIUM_PATH` to one and pass only
`--browser chromium`.

## Run the container stack on a laptop or in CI
Build both images, then run the smoke test (throwaway secrets, removed at the end):
```bash
docker build -t local/web:dev -f ops/web.Dockerfile .
docker build -t local/db:18.7-1 ops/db
ops/smoke.sh
```
To keep a stack running instead, make `ops/.env` (git-ignored) with `IMAGE=local`, `TAG=dev`,
`SECRETS_DIR=../secrets`, `PORTAL_HOST=localhost`, `BACKUP_BUCKET=unused`; put the five secret files
named in `ops/compose.yaml` in `secrets/`, readable by uids 10001 and 999; copy
`ops/app.env.example` to `ops/app.env`; then
```bash
cd ops && docker compose up -d --wait db
docker compose run --rm web python manage.py migrate
docker compose run --rm web python manage.py createcachetable
docker compose up -d --wait
docker compose run --rm web python manage.py createsuperuser
```

## Release and roll back
The server is set up once, as `ops/gcp.md` says. After that a release is one click.

**Release:** GitHub > Actions > deploy > Run workflow, on `main`, `sha` left empty. It refuses a
commit whose CI run did not pass, builds the images the registry lacks, copies `ops/` to
`/opt/portal` and runs `deploy.sh`: database up, workers stopped, migrations, everything up, Caddy
reloaded. If the new web container is not healthy, a migration fails or a worker does not stay up,
the previous image tag is put back and the run is red. It ends by asking
`https://<portal>/healthz` for `ok`.

**Roll back:** run the same workflow with the full commit id of the release to return to (the
`release ...` lines of `/opt/portal/memory.log`). Migrations are never reversed, so every release
has to run against the next one's schema: add first, remove a release later. If data is damaged, use
a point-in-time restore. GitHub keeps run history for 90 days, so an older commit has no passed run
to show and is refused: run CI on it again from a branch.

**After a release:** `/opt/portal/memory.log` records each container's memory use.

A Procrastinate upgrade has migrations marked `pre` and `post`: stop `web` and both workers for it.

## Backups
| What | When | Where | Kept |
|---|---|---|---|
| WAL: every change | continuously, at most 5 minutes behind | `gs://PROJECT-portal/pg` | 30 days of point-in-time |
| base backup | 03:30 Jacksonville (`portal-backup.timer`) and before every release | same | 30 days |
| dump, encrypted to the owner's key | 07:00 UTC (the worker) | `gs://PROJECT-portal-dumps` | 90 days |

`https://<portal>/healthz/backup` answers only `ok` or `fail`; Google's uptime check mails the owner on
`fail`. The reason is in the web log: `dc logs web | grep healthz/backup` (`dc` as in `ops/gcp.md`
section 9).

| The log says | Do |
|---|---|
| the last attempt to archive WAL failed, or no WAL archived in 20 minutes | `dc logs db` for `barman-cloud-wal-archive`: bucket name, permissions. Nothing is lost while it fails, but the WAL piles up on the disk until it works again |
| no base backup in 26 hours | `journalctl -u portal-backup`, then `sudo systemctl start portal-backup.service` |
| the disk is over 85% full | `df -h`, `docker system df` |

A release takes a base backup first and stops, changing nothing, if that fails. A failed nightly dump
is an error mail to `ADMIN_EMAILS` and does not show in `/healthz/backup`: the monthly drill also
looks at the newest file in the dumps bucket. Do not create tables or other objects in the `portal`
database as the `postgres` superuser: the dump runs as `portal` and would fail on them.
