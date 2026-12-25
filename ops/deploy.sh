#!/usr/bin/env bash
# Release one image tag on the server (platform.md section 10): deploy.sh <tag>. install.sh runs it.
# A release that does not come up puts the previous tag back. Migrations are never reversed.
set -Eeuo pipefail # -E: the trap also sees a failure inside dc
cd "${PORTAL_DIR:-/opt/portal}"
new=$1
dc() { docker compose -f compose.yaml -f compose.prod.yaml --env-file .env --env-file release.env "$@"; }
old=$(sed -n 's/^TAG=//p' release.env 2>/dev/null || true)
# A base backup of the running release first; without one, or without backup.sh, nothing changes.
[ -z "$old" ] || ./backup.sh

restore() {
  [ "$BASH_SUBSHELL" = 0 ] || return 0 # once, from the script itself
  if [ -n "$old" ]; then
    echo "deploy.sh: $new failed, going back to $old" >&2
    echo "TAG=$old" >release.env
    dc up -d
  else
    echo "deploy.sh: $new failed, and there is no earlier release" >&2
    rm -f release.env # a release that never ran is not one to go back to
  fi
}
trap restore ERR

echo "TAG=$new" >release.env
dc pull web db
dc up -d --wait db
[ -z "$old" ] || dc stop worker worker-bulk
dc run --rm -T web python manage.py migrate --noinput
dc run --rm -T web python manage.py createcachetable
dc up -d --wait --wait-timeout 180
# The workers have no health check: see that they are still the ones just started.
sleep 20
for service in worker worker-bulk; do
  container=$(dc ps -q "$service")
  state=$(docker inspect --format '{{.State.Running}} {{.RestartCount}}' "$container")
  [ "$state" = "true 0" ]
done
dc exec -T caddy caddy reload --config /etc/caddy/Caddyfile
trap - ERR # the release is up: trouble from here on does not take it back

docker image prune -af --filter until=720h || echo "deploy.sh: old images were not removed" >&2
# Memory use on the e2-small, kept in memory.log.
{
  date -u +'%F %TZ'
  echo "release $new"
  free -m
  docker stats --no-stream --format '{{.Name}} {{.MemUsage}}'
} | tee -a memory.log || echo "deploy.sh: memory use was not recorded" >&2
