#!/usr/bin/env bash
# Write the portal's secrets from Google Secret Manager to files for docker compose
# (platform.md section 6). Run as root on the VM: sudo /opt/portal/fetch-secrets.sh
# Nothing changes unless every secret is fetched. Restart the containers afterwards: they keep
# the files they started with.
set -euo pipefail
umask 077
dir=${SECRETS_DIR:-/etc/portal/secrets}

mkdir -p "$dir"
chmod 700 "$dir"
stage=$(mktemp -d "$dir/.new.XXXXXX")
trap 'rm -rf "$stage"' EXIT

fetch() { # secret name without "portal-", file, owner:group, mode
  gcloud secrets versions access latest --secret="portal-$1" >"$stage/$2"
  if [ ! -s "$stage/$2" ]; then
    echo "fetch-secrets: portal-$1 is empty" >&2
    exit 1
  fi
  chown "$3" "$stage/$2"
  chmod "$4" "$stage/$2"
}

# The app runs as uid 10001 and PostgreSQL as uid 999, inside their containers.
fetch django-secret-key django_secret_key 10001:10001 0400
fetch db-password db_password 10001:999 0440 # both read it
fetch pg-superuser-password pg_superuser_password 999:999 0400
fetch field-keys field_keys 10001:10001 0400
fetch anymail-webhook-secret anymail_webhook_secret 10001:10001 0400

mv -f "$stage"/* "$dir"/
echo "fetch-secrets: 5 secrets written to $dir"
