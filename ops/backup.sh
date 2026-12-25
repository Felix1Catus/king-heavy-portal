#!/usr/bin/env bash
# The base backup (platform.md section 8), and the removal of those past 30 days. portal-backup.timer
# runs it daily, deploy.sh before every release. WAL goes to the bucket continuously by itself.
set -euo pipefail
cd "${PORTAL_DIR:-/opt/portal}"
dc() { docker compose -f compose.yaml -f compose.prod.yaml --env-file .env --env-file release.env "$@"; }
setting() { sed -n "s/^$1=//p" .env; }

bucket=$(setting BACKUP_BUCKET)
server=$(setting BACKUP_SERVER)
server=${server:-portal}
[ -n "$bucket" ] || {
  echo "backup.sh: BACKUP_BUCKET is not set in .env" >&2
  exit 1
}
target=(--cloud-provider google-cloud-storage)

dc exec -T -u postgres db barman-cloud-backup "${target[@]}" --gzip --immediate-checkpoint \
  "gs://$bucket/pg" "$server"
dc exec -T -u postgres db barman-cloud-backup-delete "${target[@]}" \
  -r "RECOVERY WINDOW OF 30 DAYS" "gs://$bucket/pg" "$server"
dc run --rm --no-deps -T web python manage.py heartbeat basebackup # /healthz/backup reads it
