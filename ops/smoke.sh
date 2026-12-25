#!/usr/bin/env bash
# Smoke test of the container stack (the "done when" of task S4). Uses throwaway secrets and its own
# compose project, and removes both. Needs ports 80 and 443 free, no ops/app.env, and the images:
#   docker build -t local/web:dev -f ops/web.Dockerfile .
#   docker build -t local/db:18.7-2 ops/db
set -euo pipefail
cd "$(dirname "$0")"

if [ -e app.env ]; then
  echo "smoke.sh writes its own app.env: move ops/app.env aside first." >&2
  exit 1
fi
tmp=$(mktemp -d)
dc() { docker compose -p portal-smoke -f compose.yaml --env-file "$tmp/env" "$@"; }
cleanup() {
  status=$?
  [ "$status" = 0 ] || dc logs --tail 100 || true
  dc down --volumes --timeout 5 || true
  rm -rf "$tmp" app.env
}
trap cleanup EXIT
step() { echo "== $*"; }

mkdir "$tmp/secrets"
random() { python3 -c 'import secrets; print(secrets.token_urlsafe(48))'; }
for name in django_secret_key db_password pg_superuser_password; do random >"$tmp/secrets/$name"; done
python3 -c 'import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())' \
  >"$tmp/secrets/field_keys"
echo "smoke:$(random)" >"$tmp/secrets/anymail_webhook_secret"
# Readable by the app (uid 10001) and by postgres (uid 999) inside the containers.
chmod 755 "$tmp" "$tmp/secrets"
chmod 644 "$tmp/secrets/"*
printf 'IMAGE=local\nTAG=dev\nSECRETS_DIR=%s\nPORTAL_HOST=localhost\nBACKUP_BUCKET=unused\n' \
  "$tmp/secrets" >"$tmp/env"
cp app.env.example app.env

step "the server's compose files parse together"
dc -f compose.prod.yaml config --quiet

step "database, then migrations, then everything"
dc up -d --wait --wait-timeout 120 db
dc run --rm web python manage.py migrate --noinput
dc run --rm web python manage.py createcachetable
dc up -d --wait --wait-timeout 180

fetch() { # through Caddy, which signs "localhost" with its own certificate authority
  curl --silent --show-error --insecure --retry 15 --retry-delay 2 --retry-all-errors --fail "$@"
}
step "/healthz/web and a static file answer 200"
[ "$(fetch https://localhost/healthz/web)" = ok ]
fetch --output /dev/null https://localhost/static/admin/css/base.css

step "/healthz answers 200 once both workers have written a heartbeat"
[ "$(fetch https://localhost/healthz)" = ok ]

step "both workers stay up"
sleep 20
for service in worker worker-bulk; do
  state=$(docker inspect --format '{{.State.Running}} {{.RestartCount}}' "$(dc ps --quiet "$service")")
  echo "$service: running restarts = $state"
  [ "$state" = "true 0" ]
done

step "a file written by web is readable in both workers"
dc exec -T web sh -c 'echo smoke >/app/media/smoke.txt'
[ "$(dc exec -T worker cat /app/media/smoke.txt)" = smoke ]
[ "$(dc exec -T worker-bulk cat /app/media/smoke.txt)" = smoke ]

step "restore.sh and barman's cloud tools run in the database container"
dc exec -T db sh -c 'command -v restore.sh' >/dev/null
for tool in wal-archive wal-restore check-wal-archive backup backup-list backup-delete restore; do
  dc exec -T db "barman-cloud-$tool" --help >/dev/null
done

echo "smoke test passed"
