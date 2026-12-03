# Cloudflare onboarding (one-time, owner only)

Prepares a Cloudflare account so that the DEV environment can be provisioned and deployed. It takes about 30 minutes. Nothing here deploys anything, and no API token is ever pasted into a chat, a file in the repository or a command line argument.

> **Approvals needed before step 3:** R2 requires adding an R2 subscription (a payment method) to the account, even though this app stays within the free tier. Zero Trust's Free plan also asks for payment details at checkout and does not charge for up to 50 users.

Dashboard labels change from time to time. If a label differs, look for the nearest equivalent. Facts were checked against Cloudflare's documentation on 2026-12-03.

## 0. What you will need

| Value | Example | Where it is used |
| --- | --- | --- |
| Cloudflare account ID | `0123…cdef` (32 hex characters) | `terraform.tfvars`, `backend.hcl` |
| Zero Trust team domain | `lytte.cloudflareaccess.com` | `terraform.tfvars` |
| Owner email(s) | your sign-in email | `terraform.tfvars` (`allowed_emails`) |
| Hostname per environment | `dls-dev.example.com`, or `dls-api-dev.<subdomain>.workers.dev` | `terraform.tfvars` (`app_hostname`) |

## 1. Reuse what already exists

Check these before creating anything new:

- **Account:** use your existing Cloudflare account. Its free-tier allowances are shared by all three environments, and the quotas are sized for that.
- **Zero Trust:** if **Zero Trust** in the sidebar already shows a team domain (**Settings → Custom pages**, or **Settings → General**), reuse it. One team domain serves every environment.
- **Domain:** a domain already added to Cloudflare (**Websites**) can host `dls-dev.<domain>`, `dls-test.<domain>` and the production name. Without one, use the workers.dev hostnames (step 6).
- **R2:** if **R2 Object Storage** opens an overview instead of a purchase page, R2 is already enabled.
- **Old tokens:** do not reuse existing API tokens. Create the narrow tokens below.

## 2. Find the account ID

1. Sign in to <https://dash.cloudflare.com>.
2. Open **Workers & Pages** in the sidebar. The **Account ID** is shown on the right; copy it.

## 3. Enable R2 (needs your approval: payment method)

1. Sidebar: **R2 Object Storage**, then **Purchase R2** (or **Add R2 subscription to my account**).
2. Complete the checkout. Pricing is pay-as-you-go above the free tier of 10 GB-month storage, 1 million Class A and 10 million Class B operations per month; egress is free.
3. **R2 Object Storage → Create bucket**:
   - **Name:** `dls-terraform-state`
   - **Location:** Automatic (or a hint near you)
   - **Storage class:** Standard
   - Then **Create bucket**. Do not connect a custom domain, and leave **Public access** disabled.

## 4. Set up Zero Trust (Access)

1. Sidebar: **Zero Trust**. On first use, choose a **team name**; your team domain becomes `<team>.cloudflareaccess.com`. Select the **Free** plan and complete the checkout (no charge for up to 50 users).
2. **Zero Trust → Settings → Authentication → Login methods** (newer dashboards: **Integrations → Identity providers**) **→ Add new → One-time PIN → Save**. Access then emails you a code at sign-in.
3. Note the team domain. Terraform creates the Access applications and policies; do not create them by hand.

## 5. Billing notifications (recommended)

1. Sidebar: **Manage Account → Notifications → Add**.
2. Add **Usage Based Billing** and the **Billing** alerts available to your account, with your email as the destination. A charge would be unexpected; this tells you early.

## 6. Hostnames

- **With a domain on Cloudflare:** pick `dls-dev.<domain>`, `dls-test.<domain>` and a production name. Wrangler creates the custom domains on first deployment; no DNS records are needed beforehand.
- **Without a domain:**
  1. **Workers & Pages** shows your `<subdomain>.workers.dev` subdomain (choose one if asked).
  2. Use `dls-api-dev.<subdomain>.workers.dev` for DEV, and the same pattern for `test` and `prod`.

  Terraform protects that exact hostname with Access.

## 7. Create the API tokens

Open **My Profile → API Tokens → Create Token → Create Custom Token** (top-right avatar). For each token:

- set **Account Resources** to *Include → your account*;
- for the deployment token, also set **Zone Resources** to *Include → the specific zone*;
- set a **TTL** end date of, for example, one year;
- after **Continue to summary → Create Token**, store the token in your password manager. Cloudflare shows it only once.

| Token name | Permissions (Account unless noted) |
| --- | --- |
| `dls-terraform` | **D1: Edit**, **Workers R2 Storage: Edit**, **Access: Apps and Policies: Edit**, **Access: Service Tokens: Edit** |
| `dls-deploy` | **Workers Scripts: Edit**, **D1: Edit**; with a custom domain also **Zone → Workers Routes: Edit** for that zone |

Some screens label these permissions **Write** instead of **Edit**; they are equivalent.

**R2 state token:**

1. Open **R2 Object Storage → Manage R2 API Tokens → Create API token**.
2. Set **Permissions** to **Object Read & Write** and **Specify bucket(s)** to `dls-terraform-state` only.
3. Click **Create**. Keep the **Access Key ID** and **Secret Access Key**.

## 8. Put the deployment token into GitHub (not into any chat)

In a terminal at the repository root (the GitHub CLI asks for the value and does not echo it):

```sh
gh secret set CLOUDFLARE_API_TOKEN --env dev
```

The GitHub environments `dev`, `test`, `prod` (requires your approval) and `monitor` already exist.

## 9. Hand-over

Tell Claude in the chat **only these non-secret values**:

- the account ID;
- the team domain;
- the owner email(s);
- the DEV hostname;
- that steps 3–8 are done.

Explicitly approve **provisioning DEV**. Then run the commands of the [production runbook, section 2](production.md#2-provision-an-environment-terraform), where your shell holds the tokens. Alternatively, export them in the terminal that runs Claude Code, never in the chat:

```sh
read -rs CLOUDFLARE_API_TOKEN && export CLOUDFLARE_API_TOKEN          # dls-terraform
read -rs AWS_ACCESS_KEY_ID && export AWS_ACCESS_KEY_ID                # R2 state token key ID
read -rs AWS_SECRET_ACCESS_KEY && export AWS_SECRET_ACCESS_KEY        # R2 state token secret
```

## Costs (estimate for this app)

| Service | Free allowance | This app | Expected cost |
| --- | --- | --- | --- |
| Workers (Free plan) | 100,000 requests/day; over the limit requests fail (error 1027), no billing | A few hundred requests a day | $0 |
| Workers Logs | 200,000 events/day, 3 days retention | One event per request | $0 |
| D1 (Free) | 5 GB storage, 5 million rows read and 100,000 written per day; over the limit queries fail | Kilobytes; tens of writes a day | $0 |
| R2 Standard | 10 GB-month, 1 million Class A and 10 million Class B ops/month, free egress | Quotas cap storage at 9 GiB; each lesson is a few uploads and range reads | $0. Above the free tier: $0.015/GB-month, $4.50 per million Class A and $0.36 per million Class B operations |
| Zero Trust Access (Free) | Up to 50 users | 1 user | $0 |
| GitHub Actions | Free for public repositories | CI, deploys, one daily monitor run | $0 |

R2 is the only service that can bill. It stays free while stored audio is under 10 GB, and the Worker's quotas keep it at 9 GiB or less.

Sources:

- [R2 pricing](https://developers.cloudflare.com/r2/pricing/)
- [R2 get started](https://developers.cloudflare.com/r2/get-started/)
- [Workers pricing](https://developers.cloudflare.com/workers/platform/pricing/)
- [Workers limits](https://developers.cloudflare.com/workers/platform/limits/)
- [D1 limits](https://developers.cloudflare.com/d1/platform/limits/)
- [Cloudflare plans](https://www.cloudflare.com/plans/) and [Cloudflare One account limits](https://developers.cloudflare.com/cloudflare-one/account-limits/)
- [Workers roles and permissions](https://developers.cloudflare.com/workers/authorization/workers/)
- [API token permissions](https://developers.cloudflare.com/fundamentals/api/reference/permissions/)
- [Terraform remote R2 backend](https://developers.cloudflare.com/terraform/advanced-topics/remote-backend/)
- [R2 conditional operations](https://developers.cloudflare.com/r2/api/s3/conditional-operations/)
- [Access session management](https://developers.cloudflare.com/cloudflare-one/access-controls/access-settings/session-management/)
