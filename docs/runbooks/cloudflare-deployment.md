# Runbook: Cloudflare deployment and lesson upload

Deploys one environment (`dev`, `test` or `prod`) of the backend described in [ADR 0008](../architecture/adr/0008-cloudflare-backend-and-ingestion.md). Resource details, the least-privilege API token and cost assumptions are in the [Terraform README](../../infrastructure/terraform/README.md).

> **Approval required.** Creating Cloudflare resources (R2 needs a payment method), deploying to `prod` and uploading real recordings each need the owner's explicit approval.

## 1. Prerequisites (once per account)

Follow [Manual prerequisites](../../infrastructure/terraform/README.md#manual-prerequisites-terraform-cannot-or-should-not-do-these): Zero Trust team domain, an identity provider (One-time PIN), R2 enabled, billing notifications on. Create the API token listed in [API token](../../infrastructure/terraform/README.md#api-token-least-privilege).

## 2. Create resources with Terraform

```sh
cd infrastructure/terraform/environments/dev
cp terraform.tfvars.example terraform.tfvars   # git-ignored
export CLOUDFLARE_API_TOKEN=…                  # from your password manager; never in a file
terraform init && terraform plan -out=tfplan && terraform apply tfplan
```

Check the plan before applying: it must only create resources named `dls-dev…`. Never run `terraform destroy` against an environment holding lessons.

## 3. Configure Wrangler

In `apps/api/wrangler.jsonc`, under `env.<name>`, replace every placeholder with the Terraform outputs:

| Wrangler field | Terraform output |
| --- | --- |
| `d1_databases[0].database_id` | `d1_database_id` |
| `r2_buckets[0].bucket_name` | `r2_bucket_name` |
| `vars.ACCESS_TEAM_DOMAIN` | `access_team_domain` |
| `vars.ACCESS_AUD` | `access_application_aud` |
| `vars.UPLOADER_CLIENT_IDS` | `uploader_service_token_client_id` |
| `vars.ALLOWED_EMAILS` | the owner email(s) used in `terraform.tfvars` |

Add a route or custom domain for the environment's `app_hostname` (the hostname the Access application protects). These values are identifiers, not secrets. The Worker refuses to serve (HTTP 500, `internal_error` "The service is not configured.") while any value is missing or still starts with `REPLACE`.

## 4. Migrate and deploy

```sh
cd apps/api
npx wrangler d1 migrations apply dls-dev --env dev --remote
npx wrangler deploy --env dev
```

Run the CI quality gate on the commit first; deploy `test` before `prod`.

## 5. Verify

1. Open `https://<app_hostname>/api/v1/health` in a browser: Access asks for login, then the response is `{"status":"ok",…}`.
2. Without logging in (e.g. `curl -sI https://<app_hostname>/api/v1/health`) the response must be a redirect to Access or 401/403, never JSON data.
3. `GET /api/v1/usage` shows stored bytes against `MAX_STORAGE_BYTES`.

## 6. Upload processed lessons

Lessons must first be completed by `audio-processor batch` ([bilingual batch runbook](bilingual-batch.md)). Then:

```sh
export DLS_API_URL=https://<app_hostname>
export DLS_ACCESS_CLIENT_ID=$(terraform output -raw uploader_service_token_client_id)
read -rs DLS_ACCESS_CLIENT_SECRET && export DLS_ACCESS_CLIENT_SECRET   # paste; not stored in history
audio-processor upload <audio files or folders> -o <batch output dir> --podcast "<name>"
```

Use the same `--model` and `--translation-model-path` as the batch run: only lessons completed for that processing profile are uploaded. The command is safe to rerun; it resumes interrupted uploads without re-sending finished audio and writes a report to `<output>/reports/upload-*.json`. Exit code 1 means at least one file failed; the report says which step.

| Symptom | Cause and action |
| --- | --- |
| `redirected to a login page`, 401 or 403 | Wrong service token, or the token is not in the Access uploader policy |
| 500 "The service is not configured." | A Wrangler placeholder was not replaced (step 3) |
| `quota_exceeded` (507) | `MAX_STORAGE_BYTES` reached: delete lessons or raise the quota (check the R2 free tier first) |
| `payload_too_large` (413) | Audio over 95 MiB: compress it (e.g. to AAC/MP3) and reprocess |
| `not_processed` in the report | Run `batch` with the same profile first |

## 7. Rollback

`npx wrangler rollback --env <name>` restores the previous Worker version. D1 migrations are forward-only; a faulty migration is fixed by a new migration. Lesson data in R2 and D1 is never deleted by a rollback.
