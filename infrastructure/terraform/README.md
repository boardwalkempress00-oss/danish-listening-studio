# Terraform — Cloudflare infrastructure

Declares the per-environment Cloudflare resources of Danish Listening Studio (ADR 0004).

```text
modules/environment/        reusable module (+ offline tests with a mocked provider)
environments/{dev,test,prod} separate root modules, separate remote state (R2)
```

Each environment gets, named `dls-<env>…` so environments cannot collide:

| Resource | Type |
| --- | --- |
| Private R2 bucket `dls-<env>-media` (r2.dev domain explicitly disabled, no custom domain) | `cloudflare_r2_bucket`, `cloudflare_r2_managed_domain` |
| D1 database `dls-<env>` (read replication disabled) | `cloudflare_d1_database` |
| Self-hosted Access application for `app_hostname` | `cloudflare_zero_trust_access_application` |
| Reusable policies: `owner` (allow, email list), `uploader` and `monitor` (non_identity, service token) | `cloudflare_zero_trust_access_policy` |
| Uploader service token (local uploader) and monitor service token (smoke tests, monitoring; health and usage only) | `cloudflare_zero_trust_access_service_token` |

Provider: `cloudflare/cloudflare` pinned to `= 5.29.0`; `.terraform.lock.hcl` files contain hashes for `darwin_arm64` and `linux_amd64`.

## Why Wrangler deploys the Worker

The Worker script, its bindings, static assets and D1 migrations are deployed by Wrangler, not Terraform. Wrangler bundles the TypeScript, uploads assets and applies D1 migrations in order with its own migration tracking; Terraform has no bundler or migration runner and would duplicate (and fight over) the Worker definition. Terraform owns the long-lived resources; Wrangler consumes their IDs.

## Manual prerequisites, tokens and apply procedure

- **One-time account setup:** Zero Trust team domain, One-time PIN, R2 subscription, the state bucket `dls-terraform-state`, billing notifications, and least-privilege tokens. See the [Cloudflare onboarding guide](../../docs/runbooks/cloudflare-onboarding.md).
- **Provisioning per environment:** `terraform.tfvars`, `scripts/infra/terraform.sh` with the protected credential file, plan review, apply, encrypted state backup, and copying the outputs to GitHub. See the [production runbook](../../docs/runbooks/production.md#2-provision-an-environment-terraform).
- **Decisions:** [ADR 0010](../../docs/architecture/adr/0010-production-release.md).

| Credential | Used by | Permissions |
| --- | --- | --- |
| `dls-terraform` API token (`CLOUDFLARE_API_TOKEN` in the credential file) | Terraform, owner's machine | Account: D1 Edit, Workers R2 Storage Edit, Access: Apps and Policies Edit, Access: Service Tokens Edit |
| R2 state token (`AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`) | Terraform backend | Object Read & Write on `dls-terraform-state` only |
| `dls-deploy` API token (GitHub environment secret) | Deploy workflow (Wrangler) | Account: Workers Scripts Edit, D1 Edit; Zone: Workers Routes Edit with a custom domain |

## State

Each environment stores its state in the private R2 bucket `dls-terraform-state` under `<env>/terraform.tfstate` (S3 backend, `use_lockfile` locking with R2 conditional writes). The state contains the service token secrets: never copy it into the repository. Back it up with `scripts/infra/terraform.sh backup-state <env>`, which writes to `~/.config/danish-listening-studio/state-backups`, a private directory outside Git. `prevent_destroy` protects the D1 database and the R2 media bucket.

## Outputs

`configure-github.mjs` copies these into the GitHub environment; `render-wrangler.mjs` turns them into the Wrangler configuration at deployment:

```sh
terraform output -json | jq 'keys'
# account_id, allowed_emails, app_hostname, d1_database_id, d1_database_name, r2_bucket_name,
# access_application_aud, access_team_domain, uploader_service_token_client_id/_secret,
# monitor_service_token_client_id/_secret (secrets are sensitive)
```

## Cost and free-tier assumptions

These are Cloudflare-published limits at the time of writing and **may change**; check current pricing pages. Free-tier allowances are per account and shared by DEV, TEST and PROD.

- **R2**: free tier of 10 GB-month storage, 1M Class A and 10M Class B operations per month. R2 requires a payment method on the account and **bills usage beyond the free tier**.
- **D1** (Workers Free): 5 GB storage and daily read/write limits; requests fail when exceeded, no overage billing.
- **Workers Free**: 100,000 requests/day; requests fail beyond the limit, no billing.
- **Zero Trust Free**: up to 50 users.

Safeguards:

- No paid features are enabled, and read replication and the r2.dev domain are off.
- The Worker enforces a per-environment storage quota (`MAX_STORAGE_BYTES`). The quotas are dev 250 MiB, test 250 MiB and prod 2 GiB, 2.49 GiB in total. That leaves headroom under the 10 GB R2 free tier next to the account's other buckets (about 6.5 GB). This lowers the risk of charges but does not guarantee zero charges; see ADR 0010.
- The daily Monitor workflow warns when storage reaches 80% of a quota.
- Cloudflare billing notifications are enabled manually during onboarding.

## Validation (no credentials needed)

```sh
terraform fmt -check -recursive
terraform -chdir=modules/environment init -backend=false && terraform -chdir=modules/environment test
for e in dev test prod; do terraform -chdir=environments/$e init -backend=false && terraform -chdir=environments/$e validate; done
```
