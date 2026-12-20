#!/usr/bin/env bash
# Adds Danish recordings to the app in one command: local bilingual processing, upload, check.
#
#   scripts/add-lessons.sh [--env prod|test|dev] [--podcast "<name>"] [--no-official-check]
#                          <audio files or folders>...
#
# 1. `audio-processor batch`: Whisper transcription and OPUS-MT translation on this Mac, offline,
#    into data/transcripts (Git-ignored). Finished recordings are skipped, so reruns are cheap.
# 2. `audio-processor upload` through scripts/infra/terraform.sh, which takes the environment's
#    uploader token from the Terraform state into the upload's environment only. Idempotent.
# 3. For "Dansk i ørerne": scripts/corrections/official-check.mjs verifies the new lessons against
#    their official episode text and saves the corrections as a revision (ADR 0013; owner sign-in
#    in the browser). Lessons already checked are never touched again.
# Folders are searched recursively. Default environment: prod. Audio never goes anywhere but this
# Mac and the environment's private storage.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUTPUT="${DLS_LESSON_OUTPUT:-${ROOT}/data/transcripts}"
target="prod"
podcast=()
podcast_name=""
official_check=1
inputs=()

fail() {
  echo "add-lessons: $*" >&2
  exit 2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --env)
      target="${2:-}"
      shift 2
      ;;
    --podcast)
      [[ -n "${2:-}" ]] || fail "--podcast needs a name"
      podcast=(--podcast "$2")
      podcast_name="$2"
      shift 2
      ;;
    --no-official-check)
      official_check=0
      shift
      ;;
    -h | --help)
      sed -n '2,15p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    -*) fail "unknown option $1" ;;
    *)
      [[ -e "$1" ]] || fail "not found: $1"
      inputs+=("$(cd "$(dirname "$1")" && pwd)/$(basename "$1")")
      shift
      ;;
  esac
done
[[ "${target}" =~ ^(dev|test|prod)$ ]] || fail "--env must be dev, test or prod"
[[ ${#inputs[@]} -gt 0 ]] || fail "usage: add-lessons.sh [--env prod] [--podcast \"<name>\"] <audio files or folders>..."
mkdir -p "${OUTPUT}"

echo "== 1/3 processing ${#inputs[@]} input(s) locally into ${OUTPUT}"
uv run --locked --project "${ROOT}/tools/audio-processor" --extra mlx --extra translate \
  audio-processor batch --recursive --output-dir "${OUTPUT}" "${inputs[@]}"

echo "== 2/3 uploading to ${target}"
"${ROOT}/scripts/infra/terraform.sh" upload "${target}" \
  --recursive --output-dir "${OUTPUT}" ${podcast[@]+"${podcast[@]}"} "${inputs[@]}"

if [[ "${podcast_name}" == "Dansk i ørerne" && "${official_check}" == 1 ]]; then
  echo "== 3/3 official transcript check on ${target}"
  node "${ROOT}/scripts/corrections/official-check.mjs" --env "${target}"
else
  echo "== 3/3 official transcript check: not applicable"
fi
