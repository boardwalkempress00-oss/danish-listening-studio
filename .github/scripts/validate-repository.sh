#!/usr/bin/env bash
# Validates the monorepo structure and required documentation.
# Considers files that are tracked or untracked-but-not-ignored, so a local run
# before committing matches what CI will check out. Ignored files never count.
# Usage: .github/scripts/validate-repository.sh   (run from anywhere inside the repo)
set -euo pipefail

repo_root="$(git rev-parse --show-toplevel)"
cd "${repo_root}"

errors=0

# Lists repository files (tracked, plus untracked files that are not ignored).
repo_files() {
  git ls-files --cached --others --exclude-standard -- "$@"
}

fail() {
  printf '::error::%s\n' "$1"
  errors=$((errors + 1))
}

pass() {
  printf 'ok    %s\n' "$1"
}

required_directories=(
  "apps/web"
  "apps/api"
  "packages/shared"
  "tools/audio-processor"
  "infrastructure/terraform"
  ".github/workflows"
  "docs/architecture"
  "docs/architecture/adr"
  "docs/runbooks"
)

required_files=(
  "CLAUDE.md"
  "README.md"
  "CONTRIBUTING.md"
  "SECURITY.md"
  ".gitignore"
  "docs/architecture/overview.md"
  "docs/architecture/adr/0001-cloudflare-serverless.md"
  "docs/architecture/adr/0002-local-ai-processing.md"
  "docs/architecture/adr/0003-monorepo.md"
  "docs/architecture/adr/0004-environment-isolation.md"
)

adr_required_sections=(
  "**Status:**"
  "**Date:**"
  "## Context"
  "## Decision"
  "## Alternatives considered"
  "## Positive consequences"
  "## Negative consequences and trade-offs"
  "## Mitigation strategies"
  "## Conditions for revisiting"
)

echo "Required directories (must contain at least one non-ignored file):"
for dir in "${required_directories[@]}"; do
  if [[ -n "$(repo_files "${dir}/")" ]]; then
    pass "${dir}/"
  else
    fail "Missing, empty or ignored required directory: ${dir}/"
  fi
done

echo "Required files (must exist, not be ignored, and be non-empty):"
for file in "${required_files[@]}"; do
  if [[ -z "$(repo_files "${file}")" || ! -f "${file}" ]]; then
    fail "Required file is missing or ignored: ${file}"
  elif [[ ! -s "${file}" ]]; then
    fail "Required file is empty: ${file}"
  else
    pass "${file}"
  fi
done

echo "Architecture Decision Record sections:"
while IFS= read -r adr; do
  if [[ ! -f "${adr}" ]]; then
    fail "${adr} is tracked but missing from the working tree"
    continue
  fi
  missing_sections=0
  for section in "${adr_required_sections[@]}"; do
    if ! grep -qF -- "${section}" "${adr}"; then
      fail "${adr} is missing required section: ${section}"
      missing_sections=$((missing_sections + 1))
    fi
  done
  if (( missing_sections == 0 )); then
    pass "${adr}"
  fi
done < <(repo_files 'docs/architecture/adr/*.md')

echo "Local data must not be tracked:"
tracked_data="$(git ls-files --cached -- 'data/')"
if [[ -n "${tracked_data}" ]]; then
  while IFS= read -r path; do
    fail "Local data file is tracked and must be removed from Git: ${path}"
  done <<< "${tracked_data}"
else
  pass "no tracked files under data/"
fi

if (( errors > 0 )); then
  printf '\nRepository validation failed with %d error(s).\n' "${errors}"
  exit 1
fi

printf '\nRepository validation passed.\n'
