# Cloudflare onboarding (one-time, owner only)

Prepares the Cloudflare account so that DEV can be provisioned and deployed.

- **Nothing here deploys anything.**
- **No secret is ever pasted into a chat, the repository or a command-line argument.**
- **Your other buckets and resources stay untouched:** Terraform creates and manages only resources named `dls-<env>…`. It never touches other buckets such as `automation-assets`.

Dashboard labels change from time to time. If a label differs, use the nearest equivalent. Facts were checked against Cloudflare's documentation on 2026-12-03 (sources at the end).

## Progress

| # | Step | Who | Status |
| --- | --- | --- | --- |
| 1 | Cloudflare account, R2 enabled | Owner | Done |
| 2 | State bucket `dls-terraform-state` (Standard, public access disabled) and an R2 token for it only | Owner | Done |
| 3 | [Credential file](#credential-file): account ID, S3 endpoint, R2 key ID and secret | Owner | Done. Verified read-only: the token reads only `dls-terraform-state`; the DEV backend is initialized |
| 4 | [Zero Trust team domain and One-time PIN](#4-zero-trust-team-domain-and-one-time-pin) | Owner | Done (`danish-listening-studio.cloudflareaccess.com`, One-time PIN enabled) |
| 5 | [Hostnames](#5-hostnames): workers.dev, kept separate from your other domains | Decided | `dls-api-<env>.<subdomain>.workers.dev` |
| 6 | [Terraform API token `dls-terraform`](#6-terraform-api-token-dls-terraform) into the credential file | Owner | Done (verified active) |
| 7 | [Billing and usage notifications](#7-billing-and-usage-notifications) | Owner | Done |
| 8 | [Deployment token `dls-deploy`](#8-deployment-token-dls-deploy) into the credential file | Owner | Done; checked with `verify-deploy-token` and copied to GitHub `dev` |
| 9 | Status check, `terraform.tfvars`, `plan` for DEV; review | Claude, then the owner approves | Done: plan approved and applied 2026-12-03 (9 resources); `verify dev` passes; no drift; state backed up; GitHub `dev` environment configured |
| 10 | First DEV deployment | Owner approves, Claude runs | Done 2026-12-03: `https://dls-api-dev.<subdomain>.workers.dev`; Access enforced; live check 50/50; synthetic lessons; daily monitoring on |
| 11 | TEST and PROD: plans, apply, deployment | Owner approves, Claude runs | Done 2026-12-04: both applied (9 resources each), deployed at 64522d6 (PROD after GitHub approval), release checks passed, monitoring on; see the [release record](production.md#release-record) |

## Credential file

`~/.config/danish-listening-studio/cloudflare.env`:

- the directory has mode 700 and the file mode 600;
- it is outside every Git repository;
- the template is [`scripts/infra/cloudflare.env.example`](../../scripts/infra/cloudflare.env.example).

[`scripts/infra/terraform.sh`](../../scripts/infra/terraform.sh) reads it. It accepts only the names below, refuses wrong permissions and placeholders, and hands the values to Terraform as environment variables without printing them.

| Line in the file | Value | Where to find it |
| --- | --- | --- |
| `CLOUDFLARE_ACCOUNT_ID=` | 32 hex characters | **Workers & Pages** or **R2 Object Storage** overview, **Account ID** on the right |
| `R2_S3_ENDPOINT=` | `https://<account id>.r2.cloudflarestorage.com` | Shown as **S3 API** / endpoint with the R2 token (or on the bucket's **Settings**) |
| `AWS_ACCESS_KEY_ID=` | R2 **Access Key ID** | Shown once when the R2 token was created (your password manager) |
| `AWS_SECRET_ACCESS_KEY=` | R2 **Secret Access Key** | Same |
| `CLOUDFLARE_API_TOKEN=` | `dls-terraform` API token | Step 6 |
| `DLS_DEPLOY_API_TOKEN=` | `dls-deploy` API token (never used by Terraform) | Step 8 |

Replace the whole `REPLACE_…` placeholder after `=`, with no spaces or quotes. Claude can then run these checks without seeing any value:

```sh
scripts/infra/terraform.sh check                       # which names are set; permissions; outside Git
scripts/infra/terraform.sh verify-r2 --other-bucket automation-assets   # read-only R2 access check
scripts/infra/terraform.sh status                      # read-only account status (needs step 6)
scripts/infra/terraform.sh push-deploy-token dev       # dls-deploy -> GitHub secret, via stdin
```

Edit the file in a terminal editor (`nano ~/.config/danish-listening-studio/cloudflare.env`). An editor with an AI assistant, cloud sync or autosave history could copy the secrets elsewhere. The file is included in Time Machine backups unless you exclude it with `tmutil addexclusion <file>`. Your password manager remains the master copy.

## 4. Zero Trust team domain and One-time PIN

1. Sidebar: **Zero Trust**.
   - **Existing organization:** if Zero Trust opens directly, reuse it. Find the team domain under **Settings → Custom pages** (or **Settings → General**): `<team>.cloudflareaccess.com`.
   - **First use:** choose a team name, select the **Free** plan and complete the checkout. It asks for payment details but does not charge for up to 50 users.
2. **Settings → Authentication → Login methods** (newer dashboards: **Integrations → Identity providers**). If **One-time PIN** is not listed, choose **Add new → One-time PIN → Save**.
3. Do not create Access applications by hand; Terraform creates them.

Tell Claude: the team domain (not secret).

## 5. Hostnames

Each environment needs one hostname, protected by Access:

- **Domain on Cloudflare** (**Websites** lists it): use `dls-dev.<domain>`, `dls-test.<domain>` and a production name. Wrangler creates these custom domains on the first deployment; do not add DNS records for them.
- **workers.dev (chosen):** keeps the app separate from your other domains. **Workers & Pages** shows your `<subdomain>.workers.dev` (choose one if asked; changing it later changes every Worker URL). The hostnames are `dls-api-dev.<subdomain>.workers.dev`, `dls-api-test.…` and `dls-api-prod.…`. `scripts/infra/terraform.sh status` reads the subdomain and writes `terraform.tfvars`.

Cloudflare documents a hostname-based Access application on a `workers.dev` hostname, and the Worker receives the `Cf-Access-Jwt-Assertion` header it validates. Two things to know:

- **Browser Integrity Check:** workers.dev always runs it, and it rejects default library User-Agents (error 1010). The uploader and the scripts therefore send a descriptive User-Agent.
- **Confirmed for DEV (2026-12-03):** Cloudflare's API accepted the self-hosted application on `dls-api-dev.<subdomain>.workers.dev`. Enforcement can only be observed once a Worker exists on the hostname: until then workers.dev answers error 1042. `scripts/infra/terraform.sh verify dev` checks it after the first deployment. The Worker also validates the Access JWT itself, so a request that bypassed Access would still be refused.

## 6. Terraform API token `dls-terraform`

1. Top-right avatar: **My Profile → API Tokens → Create Token → Create Custom Token** (**Get started**).
2. **Token name:** `dls-terraform`.
3. **Permissions** (all **Account**):

   | Permission | Level | Why |
   | --- | --- | --- |
   | **D1** | **Edit** | Create `dls-<env>` databases |
   | **Workers R2 Storage** | **Edit** | Create `dls-<env>-media` buckets |
   | **Access: Apps and Policies** | **Edit** | Access application and policies |
   | **Access: Service Tokens** | **Edit** | Uploader and monitor tokens |
   | **Access: Organizations, Identity Providers, and Groups** | **Read** | Status check: team domain, One-time PIN |
   | **Workers Scripts** | **Read** | Status check: workers.dev subdomain |

   Some screens say **Write** instead of **Edit**; they are equivalent.
4. **Account Resources:** *Include → your account*. Optionally set a **TTL** end date, for example one year.
5. Click **Continue to summary**, then **Create Token**. Copy the token into your password manager, then into the credential file after `CLOUDFLARE_API_TOKEN=`.
6. Tell Claude it is saved. Claude runs `check` and `status`, which verify the token, Zero Trust, One-time PIN and the subdomain without showing the token.

*Workers R2 Storage: Edit* lets Terraform create the `dls-<env>-media` buckets. The account-level permission technically covers every bucket, including `automation-assets`. Terraform only changes resources in its state, and you review every plan before it is applied.

## 7. Billing and usage notifications

Your account already stores about 6.5 GB in R2, against a 10 GB-month free tier. The app's quotas (250 MiB DEV, 250 MiB TEST, 2 GiB PROD) keep its share at or below 2.67 GB. Growth in other buckets is outside the app's control.

1. **Manage Account → Notifications → Add**.
2. Add **Usage Based Billing**. If offered, set it for **R2 storage**, with a threshold such as 9 GB, and your email.
3. Add any other **Billing** alert offered.

## 8. Deployment token `dls-deploy`

1. **Create Custom Token** as in step 6, named `dls-deploy`.
2. Account permissions:
   - **Workers Scripts: Edit**;
   - **D1: Edit** (migrations);
   - **Account Settings: Read** (lets Wrangler read account details during deployment).

   No zone permissions are needed with workers.dev.
3. Paste it into the credential file after `DLS_DEPLOY_API_TOKEN=`.
4. Claude runs `scripts/infra/terraform.sh push-deploy-token dev` (and `test`), which hands it to `gh secret set` on stdin. For `prod`, consider a separate token later.

## 9. Provision DEV (after steps 3–6)

Claude then:

1. writes `terraform.tfvars` (git-ignored) from the non-secret values;
2. runs `scripts/infra/terraform.sh dev init` and `plan -out=tfplan`;
3. shows you the plan, which only creates `dls-dev…` resources.

Nothing is applied until you approve that plan. Then follow the [production runbook](production.md#2-provision-an-environment-terraform).

## Costs

| Service | Free allowance | This app | Expected cost |
| --- | --- | --- | --- |
| Workers (Free plan) | 100,000 requests/day; over the limit requests fail (error 1027), no billing | A few hundred requests a day | $0 |
| Workers Logs | 200,000 events/day, 3 days retention | One event per request | $0 |
| D1 (Free) | 5 GB storage; 5 million rows read and 100,000 written per day; over the limit queries fail | Kilobytes; tens of writes a day | $0 |
| R2 Standard (shared by all buckets of the account) | 10 GB-month storage, 1 million Class A and 10 million Class B ops/month, free egress | At most 2.49 GiB (2.67 GB) of audio and transcripts, plus kilobytes of Terraform state, next to about 6.5 GB already used | Expected $0. Above the free tier: $0.015/GB-month, $4.50 per million Class A and $0.36 per million Class B operations |
| Zero Trust Access (Free) | Up to 50 users | 1 user | $0 |
| GitHub Actions | Free for public repositories | CI, deploys, one daily monitor run | $0 |

The quotas keep the app's storage bounded, but **they do not guarantee zero charges**:

- R2 storage is billed for the whole account, as a monthly average;
- other buckets can grow;
- Cloudflare can change its free tiers;
- the app's own uploads are single requests, so there are no incomplete multipart uploads to pay for.

The daily Monitor workflow warns at 80% of each quota. The billing notification in step 7 covers the account as a whole.

Sources:

- [R2 pricing](https://developers.cloudflare.com/r2/pricing/)
- [R2 get started](https://developers.cloudflare.com/r2/get-started/)
- [Workers pricing](https://developers.cloudflare.com/workers/platform/pricing/)
- [Workers limits](https://developers.cloudflare.com/workers/platform/limits/)
- [D1 limits](https://developers.cloudflare.com/d1/platform/limits/)
- [Cloudflare plans](https://www.cloudflare.com/plans/)
- [Cloudflare One account limits](https://developers.cloudflare.com/cloudflare-one/account-limits/)
- [Workers roles and permissions](https://developers.cloudflare.com/workers/authorization/workers/)
- [API token permissions](https://developers.cloudflare.com/fundamentals/api/reference/permissions/)
- [Terraform remote R2 backend](https://developers.cloudflare.com/terraform/advanced-topics/remote-backend/)
- [R2 conditional operations](https://developers.cloudflare.com/r2/api/s3/conditional-operations/)
- [Access session management](https://developers.cloudflare.com/cloudflare-one/access-controls/access-settings/session-management/)
