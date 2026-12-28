#!/bin/bash
# Let the server answer questions from your ChatGPT plan. Run it on the Mac; it opens the browser.
# The sign-in travels over Tailscale, not through AWS, which keeps a history of commands.
. "$(dirname "$0")/common.sh"
tailscale=$(command -v tailscale || echo /Applications/Tailscale.app/Contents/MacOS/Tailscale)
reader=../backend/.venv/bin/reader
mine="${READER_CHATGPT_FILE:-$HOME/.config/tech-reader/chatgpt.json}"
server=$(server_id)
umask 077
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

# The same registration as this Mac, so both share one limit in ChatGPT, but a host id of its own.
if [ -f "$mine" ]; then jq '{client_id, subject, id_token} | with_entries(select(.value))' "$mine" > "$tmp/chatgpt.json"; fi
READER_CHATGPT_FILE="$tmp/chatgpt.json" "$reader" chatgpt sign-in

name="reader-chatgpt-$(date +%s).json"
"$tailscale" file cp --name "$name" - reader: < "$tmp/chatgpt.json"
receive="set -e; d=\$(mktemp -d); tailscale file get \$d; \
install -o 1000 -g 1000 -m 600 \$d/$name /opt/reader/private/chatgpt.json; rm \$d/$name; rmdir \$d || true; \
curl -fsS http://127.0.0.1:8000/api/ask"
command=$(aws ssm send-command --instance-ids "$server" --document-name AWS-RunShellScript \
  --parameters "$(jq -n --arg c "$receive" '{commands: [$c]}')" --query Command.CommandId --output text)
aws ssm wait command-executed --command-id "$command" --instance-id "$server" || true
answer=$(aws ssm get-command-invocation --command-id "$command" --instance-id "$server" \
  --query '[StandardOutputContent, StandardErrorContent]' --output text | redact)
if [[ $answer == *'"ready":true'* ]]; then echo "The server can answer questions now."; else echo "Failed: $answer" >&2; exit 1; fi
