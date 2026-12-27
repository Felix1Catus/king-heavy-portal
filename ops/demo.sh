#!/usr/bin/env bash
# Demo server: build this checkout on the machine and serve it over HTTPS at <ip>.sslip.io.
# Test data only: fake providers, forced test mode, no backups. Not the production path (gcp.md).
# Works as a Google Compute Engine startup script on Ubuntu 24.04 (or Debian 13), and is safe to run again:
# it updates the code and rebuilds, and keeps the secrets and the database.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive HOME=/root
repo=https://github.com/Felix1Catus/king-heavy-portal
dir=/opt/portal-src

if ! command -v docker >/dev/null; then
  apt-get update
  apt-get install -y ca-certificates curl git
  install -m 0755 -d /etc/apt/keyrings
  # shellcheck source=/dev/null
  . /etc/os-release
  curl -fsSL https://download.docker.com/linux/"$ID"/gpg -o /etc/apt/keyrings/docker.asc
  echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/$ID $VERSION_CODENAME stable" \
    >/etc/apt/sources.list.d/docker.list
  apt-get update
  apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin unattended-upgrades
fi
if ! grep -q "^/swapfile " /proc/swaps; then
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  echo '/swapfile none swap sw 0 0' >>/etc/fstab
fi

[ -d "$dir" ] || git clone "$repo" "$dir"
git -C "$dir" pull --ff-only
docker build -t local/web:dev -f "$dir/ops/web.Dockerfile" "$dir"
docker build -t local/db:18.7-2 "$dir/ops/db"

s=/etc/portal/secrets
mkdir -p "$s" && chmod 700 "$s"
random() { python3 -c 'import secrets; print(secrets.token_urlsafe(48), end="")'; }
secret() { # file, owner:group, mode, value: written once
  [ -s "$s/$1" ] || printf '%s' "$4" >"$s/$1"
  chown "$2" "$s/$1" && chmod "$3" "$s/$1"
}
secret django_secret_key 10001:10001 0400 "$(random)"
secret db_password 10001:999 0440 "$(random)"
secret pg_superuser_password 999:999 0400 "$(random)"
secret field_keys 10001:10001 0400 "$(python3 -c 'import base64,os; print(base64.urlsafe_b64encode(os.urandom(32)).decode(), end="")')"
secret anymail_webhook_secret 10001:10001 0400 "demo:$(random)"

ip=$(curl -fsS -H 'Metadata-Flavor: Google' \
  http://metadata.google.internal/computeMetadata/v1/instance/network-interfaces/0/access-configs/0/external-ip)
host="${ip//./-}.sslip.io"
cd "$dir/ops"
sed -e "s|^PUBLIC_BASE_URL=.*|PUBLIC_BASE_URL=https://$host|" \
  -e "s|^ALLOWED_HOSTS=.*|ALLOWED_HOSTS=$host,127.0.0.1|" app.env.example >app.env
# What this one server keeps across updates, one NAME=value a line, such as PROVIDER_TOWBOOK=live.
# The file is root's, on the server only; app.env is written afresh every time.
if [ -f /etc/portal/demo.env ]; then
  while IFS= read -r line || [ -n "$line" ]; do
    [[ $line =~ ^[A-Z0-9_]+= ]] || continue
    sed -i "/^${line%%=*}=/d" app.env
    printf '%s\n' "$line" >>app.env
  done </etc/portal/demo.env
fi
printf 'IMAGE=local\nTAG=dev\nPORTAL_HOST=%s\nBACKUP_BUCKET=unused\n' "$host" >.env
dc() { docker compose -f compose.yaml --env-file .env "$@"; }
dc up -d --wait db
dc run --rm -T web python manage.py migrate --noinput
dc run --rm -T web python manage.py createcachetable
dc up -d --wait --wait-timeout 300
echo "DEMO READY https://$host"
