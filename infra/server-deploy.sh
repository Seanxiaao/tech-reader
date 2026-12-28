#!/bin/bash
# Runs on the server, after server-setup.sh; sent there by deploy.sh.
set -Eeuo pipefail
trap 'echo "Release failed at line $LINENO" >&2' ERR
cd /opt/reader
[ ! -f .env ] || cp .env .env.previous
[ ! -f compose.yaml ] || cp compose.yaml compose.previous.yaml
mountpoint -q /data
install -d -o 1000 -g 1000 -m 700 private # see infra/chatgpt.sh
echo "@COMPOSE@" | base64 -d > compose.yaml
# Empty until reader-join has been run; then only this machine's tailnet name is let in.
name=$(tailscale status --json 2>/dev/null | jq -r '.Self.DNSName // "" | rtrimstr(".")' || true)
printf 'READER_VERSION=%s\nREADER_ALLOWED_HOSTS=%s\n' "@VERSION@" "$name" > .env

start() {
  docker compose up -d --wait --wait-timeout 120
  sleep 10 # long enough for a program that crashes at once to show it
  docker compose ps --format 'table {{.Service}}\t{{.Status}}'
  [ "$(docker compose ps --status running --services | sort | xargs)" = "web worker" ]
  [ "$(docker compose ps -q | xargs docker inspect --format '{{.RestartCount}}' | sort -u)" = 0 ]
  curl -fsS http://127.0.0.1:8000/api/counts; echo
}

back() { # the release failed: run the previous version again
  trap - ERR
  echo "Release failed at line $1" >&2
  docker compose logs --tail 30 >&2 || true
  if [ -f .env.previous ] && [ -f compose.previous.yaml ]; then
    cp .env.previous .env
    cp compose.previous.yaml compose.yaml
    if docker compose up -d --wait --wait-timeout 120; then
      echo "Rolled back: the previous version is running" >&2
    else
      echo "The previous version does not start either; the reader is DOWN" >&2
    fi
  fi
  exit 1
}
trap 'back $LINENO' ERR

docker compose pull -q
docker compose run --rm -T worker reader sources sync
start
docker image prune -af --filter "until=720h" >/dev/null
