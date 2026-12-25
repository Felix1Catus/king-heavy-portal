#!/usr/bin/env bash
# Install a release's ops files on the server, then deploy it. The deploy workflow copies ops/ to
# /tmp/ops and runs: sudo /tmp/ops/install.sh <tag>
set -euo pipefail
tag=$1
src=$(cd "$(dirname "$0")" && pwd)
dest=${PORTAL_DIR:-/opt/portal}

# cp writes into the existing files, so Caddy, which mounts its file, sees the new Caddyfile.
# The server's own settings never come from a checkout: "*" leaves out .env, and the other two
# are skipped.
for item in "$src"/*; do
  case ${item##*/} in app.env | release.env) continue ;; esac
  cp -R "$item" "$dest"/
done
chmod 755 "$dest"/*.sh
"$dest"/deploy.sh "$tag"

# The daily base backup, once the release is up.
units=${UNIT_DIR:-/etc/systemd/system}
cp "$dest"/systemd/portal-backup.service "$dest"/systemd/portal-backup.timer "$units"/
systemctl daemon-reload
systemctl enable --now portal-backup.timer
