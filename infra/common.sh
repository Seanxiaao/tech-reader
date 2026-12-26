# shellcheck shell=bash
# Sourced by the scripts here: settings, region and tool checks.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
[ -f .env ] || { echo "Missing infra/.env: copy infra/.env.example and fill it in." >&2; exit 1; }
set -a
# shellcheck source=/dev/null
. ./.env
set +a
[ -n "${AWS_PROFILE:-}" ] || unset AWS_PROFILE
export AWS_REGION=us-west-2 AWS_DEFAULT_REGION=us-west-2 AWS_PAGER=""
aws sts get-caller-identity >/dev/null || { echo "Not signed in to AWS." >&2; exit 1; }

server_id() {
  local id
  id=$(aws ec2 describe-instances --query 'Reservations[].Instances[].InstanceId' --output text \
    --filters Name=tag:Name,Values=tech-reader Name=instance-state-name,Values=running)
  [[ $id =~ ^i-[0-9a-f]+$ ]] || { echo "Expected one running server, found: '${id:-none}'" >&2; exit 1; }
  echo "$id"
}
