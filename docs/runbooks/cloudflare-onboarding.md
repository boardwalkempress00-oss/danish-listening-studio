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
| 3 | [Credential file](#credential-file): account ID, S3 endpoint, R2 key ID and secret | Owner | Next |
| 4 | [Zero Trust team domain and One-time PIN](#4-zero-trust-team-domain-and-one-time-pin) | Owner | Open |
| 5 | [Choose the hostnames](#5-hostnames) | Owner | Open |
| 6 | [Terraform API token `dls-terraform`](#6-terraform-api-token-dls-terraform) into the credential file | Owner | Open |
| 7 | [Billing and usage notifications](#7-billing-and-usage-notifications) | Owner | Open |
| 8 | [Deployment token `dls-deploy`](#8-deployment-token-dls-deploy) into GitHub | Owner | Open |
| 9 | `terraform.tfvars`, `init`, `plan` for DEV; review | Claude, then the owner approves | After 3–6 |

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

Replace the whole `REPLACE_…` placeholder after `=`, with no spaces or quotes. Save, then check, which prints names only:

```sh
scripts/infra/terraform.sh check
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
- **No domain:** **Workers & Pages** shows your `<subdomain>.workers.dev` (choose one if asked). The hostnames are `dls-api-dev.<subdomain>.workers.dev`, `dls-api-test.…` and `dls-api-prod.…`.

Tell Claude: the DEV hostname and the email address(es) allowed to sign in (not secret).

## 6. Terraform API token `dls-terraform`

1. Top-right avatar: **My Profile → API Tokens → Create Token → Create Custom Token** (**Get started**).
2. **Token name:** `dls-terraform`.
3. **Permissions** (all **Account**):

   | Permission | Level |
   | --- | --- |
   | **D1** | **Edit** |
   | **Workers R2 Storage** | **Edit** |
   | **Access: Apps and Policies** | **Edit** |
   | **Access: Service Tokens** | **Edit** |

   Some screens say **Write** instead of **Edit**; they are equivalent.
4. **Account Resources:** *Include → your account*. Optionally set a **TTL** end date, for example one year.
5. Click **Continue to summary**, then **Create Token**. Copy the token into your password manager, then into the credential file after `CLOUDFLARE_API_TOKEN=`.
6. Run `scripts/infra/terraform.sh check`. It should report `CLOUDFLARE_API_TOKEN: set`.

*Workers R2 Storage: Edit* lets Terraform create the `dls-<env>-media` buckets. The account-level permission technically covers every bucket, including `automation-assets`. Terraform only changes resources in its state, and you review every plan before it is applied.

## 7. Billing and usage notifications

Your account already stores about 6.5 GB in R2, against a 10 GB-month free tier. The app's quotas (250 MiB DEV, 250 MiB TEST, 2 GiB PROD) keep its share at or below 2.67 GB. Growth in other buckets is outside the app's control.

1. **Manage Account → Notifications → Add**.
2. Add **Usage Based Billing**. If offered, set it for **R2 storage**, with a threshold such as 9 GB, and your email.
3. Add any other **Billing** alert offered.

## 8. Deployment token `dls-deploy`

1. **Create Custom Token** as in step 6, named `dls-deploy`.
2. Account permissions: **Workers Scripts: Edit** and **D1: Edit**.
3. With a custom domain, also add **Zone → Workers Routes: Edit**, and under **Zone Resources** include only that zone.
4. Store it in GitHub, not in the credential file. In a terminal at the repository root:

   ```sh
   gh secret set CLOUDFLARE_API_TOKEN --env dev     # paste when asked; not echoed
   ```

   Repeat for `test`. For `prod`, consider a separate token.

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
