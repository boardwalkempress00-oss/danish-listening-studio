#!/usr/bin/env bash
# Adds Danish recordings to the app in one command: local processing, verification, upload.
#
#   scripts/add-lessons.sh [--env prod|test|dev] [--podcast "<name>"] [--publish-unverified]
#                          [--no-official-check] <audio files or folders>...
#
# 1. `audio-processor batch`: Whisper transcription and OPUS-MT translation on this Mac, offline,
#    into data/transcripts (Git-ignored). Finished recordings are skipped, so reruns are cheap.
# 2. For "Dansk i ørerne": scripts/corrections/prepare.mjs checks each lesson against its official
#    episode text on this Mac and translates the corrected Danish (ADR 0013). Lessons whose text
#    is not online yet stay pending here; run the command again later.
# 3. `audio-processor upload` through scripts/infra/terraform.sh, which takes the environment's
#    uploader token from the Terraform state into the upload's environment only. Verified lessons
#    are published with their corrected transcript in one upload (the AI transcript stays the
#    restorable original); pending ones are kept back unless --publish-unverified. Idempotent.
# No browser sign-in and no Workers AI. Folders are searched recursively. Default environment:
# prod. Audio never goes anywhere but this Mac and the environment's private storage.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUTPUT="${DLS_LESSON_OUTPUT:-${ROOT}/data/transcripts}"
target="prod"
podcast=()
podcast_name=""
official_check=1
publish_unverified=()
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
    --publish-unverified)
      publish_unverified=(--publish-unverified)
      shift
      ;;
    -h | --help)
      sed -n '2,17p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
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

verification=()
if [[ "${podcast_name}" == "Dansk i ørerne" && "${official_check}" == 1 ]]; then
  echo "== 2/3 checking against the official episode texts"
  node "${ROOT}/scripts/corrections/prepare.mjs" --output-dir "${OUTPUT}" "${inputs[@]}"
  verification=(--require-verification ${publish_unverified[@]+"${publish_unverified[@]}"})
else
  echo "== 2/3 official transcript check: not applicable"
fi

echo "== 3/3 uploading to ${target}"
"${ROOT}/scripts/infra/terraform.sh" upload "${target}" \
  --recursive --output-dir "${OUTPUT}" ${podcast[@]+"${podcast[@]}"} \
  ${verification[@]+"${verification[@]}"} "${inputs[@]}"
