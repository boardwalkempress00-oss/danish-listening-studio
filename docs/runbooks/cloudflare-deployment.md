# Runbook: Cloudflare deployment and lesson upload

Deploys one environment (`dev`, `test` or `prod`) of the backend described in [ADR 0008](../architecture/adr/0008-cloudflare-backend-and-ingestion.md). Resource details, the least-privilege API token and cost assumptions are in the [Terraform README](../../infrastructure/terraform/README.md).

> **Approval required.** Creating Cloudflare resources (R2 needs a payment method), deploying to `prod` and uploading real recordings each need the owner's explicit approval.

## 1–5. Account setup, provisioning, configuration, deployment and verification

These steps are automated and described in two places:

- the one-time account setup, in the [Cloudflare onboarding guide](cloudflare-onboarding.md);
- Terraform with remote state, GitHub configuration from Terraform outputs, the Deploy workflow (migrations, deployment, smoke test, automatic rollback) and verification, in the [production runbook](production.md).

Do not edit the `REPLACE` placeholders in `apps/api/wrangler.jsonc`. The Deploy workflow renders the real configuration from the GitHub environment settings.

## 6. Upload processed lessons

Lessons must first be completed by `audio-processor batch` ([bilingual batch runbook](bilingual-batch.md)). Then:

```sh
scripts/infra/terraform.sh upload <env> <audio files or folders> -o <batch output dir> --podcast "<name>"
```

The wrapper reads the environment's hostname and uploader token from the Terraform state, passes the token to `audio-processor upload` in its environment only, and never prints it. `scripts/add-lessons.sh` runs the batch and this upload in one go ([daily-use guide](../daily-use.md)). With `--require-verification`, lessons without a transcript verified against the official text ([official transcript check](official-transcripts.md)) are kept back as `pending_verification`; `--publish-unverified` publishes them anyway.

Use the same `--model` and `--translation-model-path` as the batch run: only lessons completed for that processing profile are uploaded. The command is safe to rerun; it resumes interrupted uploads without re-sending finished audio and writes a report to `<output>/reports/upload-*.json`. Exit code 1 means at least one file failed; the report says which step.

| Symptom | Cause and action |
| --- | --- |
| `redirected to a login page`, 401 or 403 | Wrong service token, or the token is not in the Access uploader policy |
| 500 "The service is not configured." | A Wrangler placeholder was not replaced (step 3) |
| `quota_exceeded` (507) | `MAX_STORAGE_BYTES` reached: delete lessons or raise the quota (check the R2 free tier first) |
| `payload_too_large` (413) | Audio over 95 MiB: compress it (e.g. to AAC/MP3) and reprocess |
| `not_processed` in the report | Run `batch` with the same profile first |

## 7. Rollback

See [production runbook, section 8](production.md#8-rollback-and-recovery). A rollback never deletes lesson data in R2 or D1.
