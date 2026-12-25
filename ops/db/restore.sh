#!/usr/bin/env bash
# Restore the latest base backup and replay WAL, into an empty data directory (platform.md section 8;
# docs/RUNBOOK.md, "Restore drill"). Runs in the database image, as postgres:
#   restore.sh <server> [UTC time]      for example: restore.sh portal "2026-12-24 21:00:00+00"
# Barman refuses a data directory that is not empty, so a running database cannot be overwritten.
set -euo pipefail
server=${1:?usage: restore.sh <server> [UTC time]}
S=gs://$BACKUP_BUCKET/pg
target=${2:-}
barman-cloud-restore --cloud-provider google-cloud-storage ${target:+--target-time "$target"} \
  "$S" "$server" auto "$PGDATA"
{
  echo "restore_command='barman-cloud-wal-restore --cloud-provider google-cloud-storage $S $server %f %p'"
  [ -z "$target" ] || echo "recovery_target_time='$target'"
  echo "recovery_target_action='promote'"
} >>"$PGDATA/postgresql.auto.conf"
touch "$PGDATA/recovery.signal" # PostgreSQL replays the WAL when it next starts
chmod 700 "$PGDATA"
