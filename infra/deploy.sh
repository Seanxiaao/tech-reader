#!/bin/bash
# Run a version on the server:  infra/deploy.sh [commit]     (default: the newest on main)
# To roll back, name an older commit.
. "$(dirname "$0")/common.sh"
git fetch -q origin main
version=$(git rev-parse --verify "${1:-origin/main}^{commit}")
server=$(server_id)
echo "Deploying ${version:0:7}"

remote=$(sed "s/@VERSION@/$version/; s|@COMPOSE@|$(base64 < compose.yaml | tr -d '\n')|" server-deploy.sh | base64 | tr -d '\n')
command=$(aws ssm send-command --instance-ids "$server" --document-name AWS-RunShellScript --timeout-seconds 120 \
  --parameters "commands=[\"echo $remote | base64 -d | bash\"],executionTimeout=[\"600\"]" --query Command.CommandId --output text)
status=Pending
while [[ $status =~ ^(Pending|InProgress|Delayed)$ ]]; do
  sleep 3
  status=$(aws ssm get-command-invocation --command-id "$command" --instance-id "$server" --query Status --output text 2>/dev/null || echo Pending)
done
aws ssm get-command-invocation --command-id "$command" --instance-id "$server" \
  --query '[StandardOutputContent, StandardErrorContent]' --output text | tail -40
[ "$status" = Success ] || { echo "Failed: $status" >&2; exit 1; }
