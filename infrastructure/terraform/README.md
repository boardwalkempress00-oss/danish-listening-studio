# Terraform — Cloudflare infrastructure

Declares the per-environment Cloudflare resources of Danish Listening Studio (ADR 0004).

```text
modules/environment/        reusable module (+ offline tests with a mocked provider)
environments/{dev,test,prod} separate root modules, separate local state
```

Each environment gets, named `dls-<env>…` so environments cannot collide:

| Resource | Type |
| --- | --- |
| Private R2 bucket `dls-<env>-media` (r2.dev domain explicitly disabled, no custom domain) | `cloudflare_r2_bucket`, `cloudflare_r2_managed_domain` |
| D1 database `dls-<env>` (read replication disabled) | `cloudflare_d1_database` |
| Self-hosted Access application for `app_hostname` | `cloudflare_zero_trust_access_application` |
| Reusable policies: `owner` (allow, email list) and `uploader` (non_identity, service token) | `cloudflare_zero_trust_access_policy` |
| Uploader service token | `cloudflare_zero_trust_access_service_token` |

Provider: `cloudflare/cloudflare` pinned to `= 5.29.0`; `.terraform.lock.hcl` files contain hashes for `darwin_arm64` and `linux_amd64`.

## Why Wrangler deploys the Worker

The Worker script, its bindings, static assets and D1 migrations are deployed by Wrangler, not Terraform. Wrangler bundles the TypeScript, uploads assets and applies D1 migrations in order with its own migration tracking; Terraform has no bundler or migration runner and would duplicate (and fight over) the Worker definition. Terraform owns the long-lived resources; Wrangler consumes their IDs.

## Manual prerequisites (Terraform cannot or should not do these)

1. **Zero Trust organization / team domain** (`<team>.cloudflareaccess.com`) on the Free plan, created in the dashboard.
2. **Identity provider**, e.g. One-time PIN, enabled in Zero Trust settings. These are account-wide settings shared by all environments and intentionally not managed here.
3. **Enable R2** on the account (requires a payment method on file, see cost below).
4. **Billing notifications**: enable usage/billing alerts in the dashboard (recommended).
5. DNS record / Worker custom domain for each `app_hostname` (managed by Wrangler routes or the dashboard).

## API token (least privilege)

Create one account-scoped token restricted to this single account. Permission groups as named in the Cloudflare dashboard:

| Purpose | Permission |
| --- | --- |
| Terraform | Account › D1 › Edit |
| Terraform | Account › Workers R2 Storage › Edit |
| Terraform | Account › Access: Apps and Policies › Edit |
| Terraform | Account › Access: Service Tokens › Edit |
| Wrangler deploy | Account › Workers Scripts › Edit |
| Wrangler deploy (only with a custom domain route) | Zone › Workers Routes › Edit |

Prefer separate tokens for Terraform (run locally by the owner) and CI/Wrangler. Verify the exact names in the token UI before creating it.

## Apply procedure (owner only, after approval)

```sh
cd environments/dev                      # or test / prod
cp terraform.tfvars.example terraform.tfvars   # git-ignored; fill in real values
export CLOUDFLARE_API_TOKEN=…            # never written to a file or variable
terraform init
terraform plan -out=tfplan
terraform apply tfplan
```

State is local (`terraform.tfstate`, git-ignored). It contains the uploader service token secret: keep it private and backed up, never commit it. A remote backend can be added later via an ADR.

## Feeding outputs into Wrangler and the uploader

```sh
terraform output -raw d1_database_id        # wrangler d1_databases.database_id
terraform output -raw d1_database_name      # wrangler d1_databases.database_name
terraform output -raw r2_bucket_name        # wrangler r2_buckets.bucket_name
terraform output -raw access_application_aud   # Worker var/secret for JWT validation
terraform output -raw access_team_domain
terraform output -raw uploader_service_token_client_id
terraform output -raw uploader_service_token_client_secret   # sensitive; local uploader config only
```

## Cost and free-tier assumptions

These are Cloudflare-published limits at the time of writing and **may change**; check current pricing pages. Free-tier allowances are per account and shared by DEV, TEST and PROD.

- **R2**: free tier of 10 GB-month storage, 1M Class A and 10M Class B operations per month. R2 requires a payment method on the account and **bills usage beyond the free tier**.
- **D1** (Workers Free): 5 GB storage and daily read/write limits; requests fail when exceeded, no overage billing.
- **Workers Free**: 100,000 requests/day; requests fail beyond the limit, no billing.
- **Zero Trust Free**: up to 50 users.

Safeguards: no paid features are enabled; read replication and the r2.dev domain are off; the application enforces a per-environment storage quota (`MAX_STORAGE_BYTES`, implemented in the Worker); enable Cloudflare billing notifications manually.

## Validation (no credentials needed)

```sh
terraform fmt -check -recursive
terraform -chdir=modules/environment init -backend=false && terraform -chdir=modules/environment test
for e in dev test prod; do terraform -chdir=environments/$e init -backend=false && terraform -chdir=environments/$e validate; done
```
