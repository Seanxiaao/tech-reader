#!/bin/bash
# Runs on the server; sent there by deploy.sh.
set -euo pipefail
for _ in $(seq 120); do [ -f /opt/reader/ready ] && break; sleep 5; done # first boot installs packages
[ -f /opt/reader/ready ] || { echo "First boot is not finished; see /var/log/cloud-init-output.log" >&2; exit 1; }
cd /opt/reader
mountpoint -q /data
echo "@COMPOSE@" | base64 -d > compose.yaml
# Empty until reader-join has been run; then only this machine's tailnet name is let in.
name=$(tailscale status --json 2>/dev/null | jq -r '.Self.DNSName // "" | rtrimstr(".")' || true)
printf 'READER_VERSION=%s\nREADER_ALLOWED_HOSTS=%s\n' "@VERSION@" "$name" > .env
docker compose pull -q
docker compose run --rm -T worker reader sources sync
docker compose up -d --wait --wait-timeout 120
docker compose ps --format 'table {{.Service}}\t{{.Status}}'
curl -fsS http://127.0.0.1:8000/api/counts; echo
docker image prune -af --filter "until=720h" >/dev/null
