#!/usr/bin/env bash
# Deploy one commit on the server; go back to the previous commit if it doesn't come up ready.
# Run as root by CI through SSM:  git show <sha>:deploy/server-deploy.sh | bash -s <sha>
# It does not run database role scripts: those stay manual (see CLAUDE.md commands).
set -euo pipefail

C="docker compose -f docker-compose.yml -f docker-compose.prod.yml"
READY='import urllib.request; urllib.request.urlopen("http://127.0.0.1:8000/ready", timeout=10)'

# Services that read a bind-mounted config file only at start. `up` recreates a container only
# when its compose settings change, not when the file it mounts changes, so these are recreated
# whenever their file differs between the two commits. (Found live: a new Caddyfile that blocks
# /metrics was not applied until Caddy was recreated.)
changed_services() {
  git diff --name-only "$1" "$2" | awk '
    $0 == "deploy/Caddyfile" { print "caddy" }
    $0 == "deploy/monitoring/prometheus.yml" || $0 == "deploy/monitoring/alerts.yml" { print "prometheus" }
    $0 == "deploy/monitoring/alertmanager.yml" { print "alertmanager" }
    $0 ~ /^deploy\/monitoring\/grafana\// { print "grafana" }
  ' | sort -u
}

up() {
  local from="$1" to="$2" services
  services=$(changed_services "$from" "$to")
  $C build -q </dev/null && $C up -d --wait </dev/null || return 1
  if [ -n "$services" ]; then
    echo "config changed, recreating: $(echo $services)"
    # shellcheck disable=SC2086
    $C up -d --wait --no-deps --force-recreate $services </dev/null || return 1
  fi
  $C exec -T api python -c "$READY" </dev/null
}

main() {
  local sha="${1:?usage: server-deploy.sh <commit sha>}"
  [[ "$sha" =~ ^[0-9a-f]{40}$ ]] || { echo "not a full commit sha" >&2; exit 2; }
  cd "${QC_APP_DIR:-/opt/querycast}"
  local old
  old=$(git rev-parse HEAD)
  git fetch -q origin main
  # Forward only: an older CI run finishing late must not downgrade the server.
  git merge -q --ff-only "$sha"
  echo "deploying $(git rev-parse --short HEAD) (was ${old:0:7})"
  if up "$old" "$(git rev-parse HEAD)"; then
    echo "deployed $(git rev-parse --short HEAD)"
    return 0
  fi
  echo "new version is not ready, rolling back to ${old:0:7}" >&2
  git reset -q --hard "$old"
  up "$sha" "$old" || { echo "ROLLBACK ALSO FAILED" >&2; exit 4; }
  echo "rolled back to ${old:0:7}" >&2
  exit 3
}

main "$@"
