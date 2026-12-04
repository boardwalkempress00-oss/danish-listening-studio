#!/usr/bin/env bash
# Runs Terraform for one environment with the Cloudflare credentials from a protected file
# outside the repository, without printing them or passing them as command-line arguments.
#
#   scripts/infra/terraform.sh <dev|test|prod> <terraform arguments...>
#   scripts/infra/terraform.sh dev init
#   scripts/infra/terraform.sh dev plan -out=tfplan
#   scripts/infra/terraform.sh check        # validates the credential file, prints names only
#   scripts/infra/terraform.sh verify-r2 [--other-bucket <name>]   # read-only R2 access check
#   scripts/infra/terraform.sh status [--write-tfvars <env> --email <owner>]   # read-only account status
#   scripts/infra/terraform.sh verify <dev|test|prod>   # read-only check of provisioned resources
#   scripts/infra/terraform.sh verify-deploy-token   # read-only check of DLS_DEPLOY_API_TOKEN
#   scripts/infra/terraform.sh push-deploy-token <dev|test|prod>   # verify, then -> GitHub secret
#   scripts/infra/terraform.sh backup-state <dev|test|prod>   # state copy next to the credential file
#
# Credential file: $DLS_CREDENTIALS_FILE, default ~/.config/danish-listening-studio/cloudflare.env
# (template: scripts/infra/cloudflare.env.example). It must belong to you, with mode 600 in a
# directory with mode 700. It is parsed, never executed: only the names below are accepted.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
FILE="${DLS_CREDENTIALS_FILE:-${HOME}/.config/danish-listening-studio/cloudflare.env}"
ALLOWED=(CLOUDFLARE_ACCOUNT_ID R2_S3_ENDPOINT AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY CLOUDFLARE_API_TOKEN DLS_DEPLOY_API_TOKEN)
# Needed for every Terraform command (state access) and for plan/apply (provider).
STATE_NAMES=(CLOUDFLARE_ACCOUNT_ID R2_S3_ENDPOINT AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY)

fail() {
  echo "terraform.sh: $*" >&2
  exit 1
}

# GNU stat first (Linux); BSD stat (macOS) rejects -c and falls through.
mode_of() {
  stat -c '%a' "$1" 2>/dev/null || stat -f '%Lp' "$1"
}

owner_of() {
  stat -c '%u' "$1" 2>/dev/null || stat -f '%u' "$1"
}

[[ -f "${FILE}" && ! -L "${FILE}" ]] || fail "credential file not found (or a symlink): ${FILE}"
[[ "$(owner_of "${FILE}")" == "$(id -u)" ]] || fail "${FILE} must be owned by you"
[[ "$(mode_of "${FILE}")" == "600" ]] || fail "${FILE} must have mode 600 (chmod 600 '${FILE}')"
[[ "$(mode_of "$(dirname "${FILE}")")" == "700" ]] ||
  fail "$(dirname "${FILE}") must have mode 700 (chmod 700 '$(dirname "${FILE}")')"
if git -C "$(dirname "${FILE}")" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  fail "${FILE} is inside a Git working tree; keep it outside any repository"
fi

# Bash 3.2 compatible (macOS): one variable per accepted name, prefixed with v_.
v_CLOUDFLARE_ACCOUNT_ID=""
v_R2_S3_ENDPOINT=""
v_AWS_ACCESS_KEY_ID=""
v_AWS_SECRET_ACCESS_KEY=""
v_CLOUDFLARE_API_TOKEN=""
v_DLS_DEPLOY_API_TOKEN=""
line_number=0
while IFS= read -r line || [[ -n "${line}" ]]; do
  line_number=$((line_number + 1))
  line="${line%$'\r'}"
  [[ -z "${line//[[:space:]]/}" || "${line}" =~ ^[[:space:]]*# ]] && continue
  [[ "${line}" =~ ^([A-Z0-9_]+)=(.*)$ ]] || fail "line ${line_number}: expected NAME=value"
  name="${BASH_REMATCH[1]}"
  value="${BASH_REMATCH[2]}"
  allowed=false
  for candidate in "${ALLOWED[@]}"; do [[ "${candidate}" == "${name}" ]] && allowed=true; done
  [[ "${allowed}" == true ]] || fail "line ${line_number}: unknown name ${name}"
  # Optional surrounding quotes.
  if [[ "${value}" =~ ^\"(.*)\"$ || "${value}" =~ ^\'(.*)\'$ ]]; then value="${BASH_REMATCH[1]}"; fi
  printf -v "v_${name}" '%s' "${value}"
done <"${FILE}"

present() {
  local variable="v_$1"
  local value="${!variable}"
  [[ -n "${value}" && "${value}" != REPLACE_* ]]
}

missing=()
for name in "${STATE_NAMES[@]}"; do present "${name}" || missing+=("${name}"); done
((${#missing[@]} == 0)) || fail "missing in ${FILE}: ${missing[*]}"

account="${v_CLOUDFLARE_ACCOUNT_ID}"
endpoint="${v_R2_S3_ENDPOINT%/}"
[[ "${account}" =~ ^[0-9a-f]{32}$ ]] || fail "CLOUDFLARE_ACCOUNT_ID must be 32 lowercase hex characters"
[[ "${endpoint}" =~ ^https://${account}(\.[a-z]+)?\.r2\.cloudflarestorage\.com$ ]] ||
  fail "R2_S3_ENDPOINT must be https://<CLOUDFLARE_ACCOUNT_ID>[.<jurisdiction>].r2.cloudflarestorage.com"

export AWS_ACCESS_KEY_ID="${v_AWS_ACCESS_KEY_ID}"
export AWS_SECRET_ACCESS_KEY="${v_AWS_SECRET_ACCESS_KEY}"
export AWS_ENDPOINT_URL_S3="${endpoint}"
export TF_VAR_account_id="${account}"
export CLOUDFLARE_ACCOUNT_ID="${account}"
if present CLOUDFLARE_API_TOKEN; then
  export CLOUDFLARE_API_TOKEN="${v_CLOUDFLARE_API_TOKEN}"
  provider="set"
else
  unset CLOUDFLARE_API_TOKEN
  provider="missing (needed for plan and apply)"
fi
deploy_token="${v_DLS_DEPLOY_API_TOKEN}"
present DLS_DEPLOY_API_TOKEN && deploy="set" || deploy="missing (needed for GitHub deployments)"
unset v_CLOUDFLARE_ACCOUNT_ID v_R2_S3_ENDPOINT v_AWS_ACCESS_KEY_ID v_AWS_SECRET_ACCESS_KEY v_CLOUDFLARE_API_TOKEN v_DLS_DEPLOY_API_TOKEN

environment="${1:-}"
if [[ "${environment}" == "check" ]]; then
  echo "Credential file ${FILE}: OK (mode 600, outside Git)."
  echo "  CLOUDFLARE_ACCOUNT_ID, R2_S3_ENDPOINT, AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY: set"
  echo "  CLOUDFLARE_API_TOKEN: ${provider}"
  echo "  DLS_DEPLOY_API_TOKEN: ${deploy}"
  exit 0
fi
if [[ "${environment}" == "verify-deploy-token" || "${environment}" == "push-deploy-token" ]]; then
  target="${2:-}"
  if [[ "${environment}" == "push-deploy-token" && ! "${target}" =~ ^(dev|test|prod)$ ]]; then
    fail "usage: terraform.sh push-deploy-token <dev|test|prod>"
  fi
  [[ "${deploy}" == "set" ]] || fail "DLS_DEPLOY_API_TOKEN is missing in ${FILE}"
  # Passed in the environment of this one command only, never as an argument.
  DLS_DEPLOY_TOKEN_CHECK="${deploy_token}" node "${ROOT}/scripts/infra/deploy-token-check.mjs" ||
    fail "the deployment token did not pass its check; nothing was sent to GitHub"
  [[ "${environment}" == "verify-deploy-token" ]] && exit 0
  # printf is a shell builtin: the token reaches gh on stdin, never in a process argument list.
  printf '%s' "${deploy_token}" | gh secret set CLOUDFLARE_API_TOKEN --env "${target}"
  echo "GitHub secret CLOUDFLARE_API_TOKEN set for environment ${target} (value not shown)."
  exit 0
fi
unset deploy_token
if [[ "${environment}" == "backup-state" ]]; then
  target="${2:-}"
  [[ "${target}" =~ ^(dev|test|prod)$ ]] || fail "usage: terraform.sh backup-state <dev|test|prod>"
  # Same protection as the credential file (directory 700, file 600), outside any repository.
  backups="$(dirname "${FILE}")/state-backups"
  (umask 077 && mkdir -p "${backups}")
  chmod 700 "${backups}"
  out="${backups}/${target}-$(date -u +%Y%m%dT%H%M%SZ).tfstate"
  (umask 077 && terraform -chdir="${ROOT}/infrastructure/terraform/environments/${target}" state pull >"${out}")
  [[ -s "${out}" ]] || fail "the state of ${target} is empty; nothing backed up"
  echo "State of ${target} saved to ${out} (mode 600; contains service token secrets)."
  exit 0
fi
if [[ "${environment}" == "status" ]]; then
  shift
  exec node "${ROOT}/scripts/infra/cloudflare-status.mjs" "$@"
fi
if [[ "${environment}" == "verify" ]]; then
  # Read-only check of an environment's resources and Access protection.
  shift
  exec node "${ROOT}/scripts/infra/verify-environment.mjs" "$@"
fi
# One Terraform output of an environment, for the commands below (never printed by them).
output() { terraform -chdir="${ROOT}/infrastructure/terraform/environments/$1" output -raw "$2"; }
if [[ "${environment}" == "upload" ]]; then
  # Uploads processed lessons with the environment's uploader token (audio-processor upload):
  #   terraform.sh upload <dev|test|prod> <audio files or folders> -o data/transcripts [--podcast …]
  # The token goes from the state into this command's environment only.
  target="${2:-}"
  [[ "${target}" =~ ^(dev|test|prod)$ ]] || fail "usage: terraform.sh upload <dev|test|prod> <upload arguments...>"
  shift 2
  host="$(output "${target}" app_hostname)" || fail "no Terraform outputs for ${target}; apply it first"
  DLS_ACCESS_CLIENT_ID="$(output "${target}" uploader_service_token_client_id)"
  DLS_ACCESS_CLIENT_SECRET="$(output "${target}" uploader_service_token_client_secret)"
  export DLS_ACCESS_CLIENT_ID DLS_ACCESS_CLIENT_SECRET
  exec uv run --locked --project "${ROOT}/tools/audio-processor" audio-processor upload \
    --api-url "https://${host}" "$@"
fi
if [[ "${environment}" == "release-check" ]]; then
  # Everything after a deployment, in one command: verify the resources and Access, seed the
  # synthetic lessons (dev and test only), run the live security and PWA check with both service
  # tokens, then enable daily monitoring. Token secrets come from the state into the environment
  # of the checks only: never printed, never in a process argument list.
  target="${2:-}"
  [[ "${target}" =~ ^(dev|test|prod)$ ]] || fail "usage: terraform.sh release-check <dev|test|prod>"
  host="$(output "${target}" app_hostname)" || fail "no Terraform outputs for ${target}; apply it first"
  url="https://${host}"
  echo "== 1/4 resources and Access (${target})"
  node "${ROOT}/scripts/infra/verify-environment.mjs" "${target}" || fail "verification failed"
  DLS_UPLOADER_CLIENT_ID="$(output "${target}" uploader_service_token_client_id)"
  DLS_UPLOADER_CLIENT_SECRET="$(output "${target}" uploader_service_token_client_secret)"
  DLS_MONITOR_CLIENT_ID="$(output "${target}" monitor_service_token_client_id)"
  DLS_MONITOR_CLIENT_SECRET="$(output "${target}" monitor_service_token_client_secret)"
  export DLS_UPLOADER_CLIENT_ID DLS_UPLOADER_CLIENT_SECRET DLS_MONITOR_CLIENT_ID DLS_MONITOR_CLIENT_SECRET
  lesson=""
  if [[ "${target}" != "prod" ]]; then
    echo "== 2/4 synthetic lessons"
    DLS_ACCESS_CLIENT_ID="${DLS_UPLOADER_CLIENT_ID}" DLS_ACCESS_CLIENT_SECRET="${DLS_UPLOADER_CLIENT_SECRET}" \
      node "${ROOT}/scripts/deploy/seed-synthetic.mjs" --url "${url}" || fail "seeding failed"
    # The first synthetic lesson ("Morgenmad"); its ID derives from its generated content.
    lesson="e5faa9f0ffb2884a3e17b4bd54207a78"
  else
    echo "== 2/4 synthetic lessons: skipped (prod holds real lessons only)"
  fi
  echo "== 3/4 live security and PWA check"
  node "${ROOT}/scripts/deploy/live-check.mjs" --url "${url}" ${lesson:+--lesson "${lesson}"} ||
    fail "the live check failed; monitoring not enabled"
  unset DLS_UPLOADER_CLIENT_ID DLS_UPLOADER_CLIENT_SECRET DLS_MONITOR_CLIENT_ID DLS_MONITOR_CLIENT_SECRET
  echo "== 4/4 daily monitoring"
  node "${ROOT}/scripts/deploy/configure-github.mjs" "${target}" --enable-monitor
  echo "Release check of ${target} passed: ${url}"
  exit 0
fi
if [[ "${environment}" == "usage" ]]; then
  # Read-only account-wide usage against the free tier (scripts/infra/account-usage.mjs).
  shift
  exec node "${ROOT}/scripts/infra/account-usage.mjs" "$@"
fi
if [[ "${environment}" == "verify-r2" ]]; then
  # Read-only R2 check of the state credentials (scripts/infra/r2-check.mjs).
  shift
  exec node "${ROOT}/scripts/infra/r2-check.mjs" "$@"
fi
[[ "${environment}" =~ ^(dev|test|prod)$ ]] || fail "usage: terraform.sh <dev|test|prod|check> <terraform arguments...>"
shift
exec terraform -chdir="${ROOT}/infrastructure/terraform/environments/${environment}" "$@"
