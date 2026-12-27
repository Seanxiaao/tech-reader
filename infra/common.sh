# shellcheck shell=bash
# Sourced by the scripts here: settings, region and tool checks.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
if [ -f .env ]; then # GitHub Actions has none, and needs none
  set -a
  # shellcheck source=/dev/null
  . ./.env
  set +a
fi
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

# CI logs are public: hide account ids, resource ids, addresses and tailnet names.
redact() {
  sed -E -e 's/[0-9]{12}/<account>/g' -e 's/([a-z]+)-?[0-9a-f]{17}/<\1>/g' \
    -e 's/[A-Za-z0-9._+-]+@[A-Za-z0-9-]+\.[A-Za-z0-9.-]+/<email>/g' -e 's/[A-Za-z0-9.-]+\.ts\.net/<tailnet>/g' \
    -e 's/[0-9]{1,3}(\.[0-9]{1,3}){3}/<ip>/g'
}
