# ADR 0010: Production Release: Deployment, State, Credentials and Operations

- **Status:** Accepted
- **Date:** 2026-12-03

## Context

Milestone 5 takes the app from the local stack to Cloudflare in three isolated environments (DEV, TEST, PROD, [ADR 0004](0004-environment-isolation.md)). We need:

- repeatable deployments with health checks and rollback;
- Terraform state that is not lost and not committed;
- least-privilege credentials;
- monitoring;
- cost limits.

It runs for one person, on free tiers, from a public GitHub repository, so workflow logs are public.

## Decision

1. **Terraform owns the long-lived resources; Wrangler deploys the code** (unchanged from [ADR 0008](0008-cloudflare-backend-and-ingestion.md)).
   - The owner runs Terraform on their own machine.
   - GitHub Actions never holds infrastructure credentials or Terraform state.
2. **Remote state in R2.**
   - Each environment root uses the S3 backend against a private bucket `dls-terraform-state`, with key `<env>/terraform.tfstate`. The non-secret settings are in each root's `versions.tf`.
   - State locking uses `use_lockfile`, which relies on R2's support for conditional `PutObject` (`If-None-Match`).
   - The bucket is created once in the dashboard and reached with an R2 token scoped to that one bucket (Object Read & Write).
   - **Local credentials:** all Terraform credentials live in `~/.config/danish-listening-studio/cloudflare.env`, outside the repository, in a directory with mode 700 and a file with mode 600. `scripts/infra/terraform.sh` parses it (it never executes it) and refuses wrong permissions, unknown names, placeholders, an endpoint for another account, and a location inside a Git repository. It passes the values to Terraform as environment variables only (`AWS_*`, `AWS_ENDPOINT_URL_S3`, `TF_VAR_account_id`, `CLOUDFLARE_API_TOKEN`), never as arguments, and prints names only.
   - The state holds the service-token secrets. After each apply, `scripts/infra/terraform.sh backup-state <env>` keeps a copy next to the credential file, with the same protection: directory 700, file 600, outside Git.
   - `prevent_destroy` guards the D1 database and the R2 media bucket.
3. **Three credentials, each with one purpose:**

   | Credential | Where it lives | Permissions |
   | --- | --- | --- |
   | Infrastructure token | Owner's machine (`CLOUDFLARE_API_TOKEN` env var, from a password manager) | Account: D1 Edit, Workers R2 Storage Edit, Access: Apps and Policies Edit, Access: Service Tokens Edit |
   | State token | Owner's machine (`AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY`) | R2 Object Read & Write on `dls-terraform-state` only |
   | Deployment token | GitHub environment secret `CLOUDFLARE_API_TOKEN` (per environment; prod may use its own) | Account: Workers Scripts Edit, D1 Edit (migrations, Time Travel bookmark); Zone: Workers Routes Edit only with a custom domain |

   Service tokens created by Terraform:

   - **Uploader:** stays on the owner's machine and is used by `audio-processor upload`.
   - **Monitor:** stored as a GitHub secret. The Worker lets it read only `/health`, `/usage` and `/me`; it cannot read lessons or upload.
4. **Configuration is rendered, not committed.**
   - `scripts/deploy/configure-github.mjs` copies the Terraform outputs into GitHub environment variables. The allowed emails and the monitor secret go into environment secrets, passed to `gh` on stdin.
   - At deploy time, `scripts/deploy/render-wrangler.mjs` merges these into the `wrangler.jsonc` template, validates them and writes a git-ignored `wrangler.<env>.deploy.json`.
   - The template's `REPLACE` placeholders are never edited by hand, and no value is printed.
5. **Deployment workflow (`.github/workflows/deploy.yml`):**
   - **Trigger:** manual dispatch from `main`, or automatic to dev after CI succeeds on `main` (opt-in with the repository variable `DLS_AUTO_DEPLOY_DEV=true`).
   - **CI gate:** the commit must have a successful CI run on `main`.
   - **GitHub environments:** `dev` and `test` deploy only from `main`; `prod` additionally requires the owner's approval.
   - **Steps, in order:**
     1. record the rollback point (current Worker version and D1 Time Travel bookmark);
     2. apply D1 migrations;
     3. `wrangler deploy`;
     4. run the smoke test.
   - **Automatic rollback:** if the smoke test fails, the workflow rolls the Worker back to the recorded version.
6. **Smoke test** (`scripts/deploy/smoke.mjs`) checks that:
   - the site is reached over HTTPS;
   - anonymous requests to the API and the web app are blocked by Access;
   - health reports D1 and R2 as healthy, with the expected environment and the deployed version;
   - the monitor token is refused for private data;
   - the app shell, manifest, service worker and icon are served.
7. **Migrations are forward-only and backward-compatible.** The previous Worker version must keep working on the new schema, because a rollback does not undo migrations. Data recovery uses D1 Time Travel, which keeps 7 days on Workers Free.
8. **Monitoring** (`.github/workflows/monitor.yml`):
   - **Daily check:** health and storage for each configured environment, with the monitor token. A failure makes GitHub email the owner.
   - **Logs:** Workers Logs (observability) keeps the structured request logs.
9. **Cost safeguards:**
   - **Storage budget.** The R2 free tier (10 GB-month of Standard storage) is shared by the whole account, and the owner's other buckets already use about 6.5 GB. The quotas are therefore 2.49 GiB (2.67 GB) in total:
     - dev: 250 MiB;
     - test: 250 MiB;
     - prod: 2 GiB, about 35 hours of 128 kbit/s MP3.

     That puts the planned total near 9.2 GB. The remaining headroom of about 0.8 GB covers the Terraform state (kilobytes) and growth elsewhere. Pending uploads count toward the quota at their declared size, and uploads are single requests rather than multipart, so abandoned uploads leave no unaccounted parts.
   - **Not a guarantee of zero charges:**
     - usage by other buckets is outside the app's control;
     - the free tier is measured as a monthly average;
     - operation counts and Cloudflare's prices can change.
   - The Worker refuses uploads above its quota (507), and monitoring warns at 80%.
   - The account stays on Workers Free, where exceeding a limit fails requests instead of billing.
   - Billing notifications in the dashboard are part of onboarding.
10. **Hostnames:** the owner chose workers.dev hostnames, which keep the app separate from their other domains. workers.dev always applies Cloudflare's Browser Integrity Check, so every script and the uploader send a descriptive `User-Agent`. Each environment uses either a custom domain on a Cloudflare zone, or its `dls-api-<env>.<subdomain>.workers.dev` hostname. Either way, it is protected by a hostname-based Access application, and preview URLs stay disabled.
11. **Defects fixed in this milestone:**
    - **Vocabulary tombstones on the server (migration `0003`):** a deleted ID is never recreated, and a later write gets 410 `gone`.
    - **Sign-out:** sends the user to the Access logout and first removes all local data.
    - **Service worker:**
      - it never handles `/cdn-cgi/`;
      - it caches only the root page as the app shell, so an Access login or logout page can never replace it.

## Alternatives considered

| Alternative | Reason not chosen |
| --- | --- |
| Terraform in GitHub Actions | Puts the infrastructure token and the state (with service token secrets) into CI, for a change made a few times a year |
| HCP Terraform (Terraform Cloud) state | Another account and vendor; R2 is already required and is free at this size |
| Local state only | A lost laptop loses the state, and with it the ability to manage resources safely |
| Committing resource IDs to `wrangler.jsonc` | The owner's email would be public in a public repository, and every environment change would need a commit |
| Using the uploader token for smoke tests | It can upload and overwrite lessons; a CI secret should not have that power |
| Cloudflare Workers Builds (Git integration) | Bypasses the repository's CI gate and environment approvals |
| Gradual deployments (percentage rollouts) | One user; the smoke test plus automatic rollback gives the same safety more simply |
| Service worker serving cached audio ranges, for memory efficiency | Evaluated again; see the note under consequences. The object URL stays for now |

## Positive consequences

- One command per environment after `terraform apply` makes it deployable. Every deployment is gated by CI, smoke-tested and rolled back automatically if broken.
- No credential with infrastructure, upload or owner rights is stored in GitHub. A leaked monitor token reveals only health and storage totals.
- Deleted vocabulary stays deleted. A shared or lost device can be cleared by signing out.

## Negative consequences and trade-offs

- **Manual setup:** the state bucket and the first Terraform runs are manual steps for the owner.
- **Scope of the deployment token:** D1 and Workers permissions cannot be limited to one environment's resources, so the deployment token could change other environments. GitHub environment approval and separate prod tokens mitigate this.
- **Rollback limits:** a rollback restores the Worker, not the schema. A faulty migration needs a fix-forward migration or a Time Travel restore, and a restore also loses progress written after the bookmark.
- **No live UI tests:** Access protects the deployed web app with a one-time PIN, so the live checks run with the monitor service token and cannot test the UI as the owner. UI checks after deployment are manual (see the [iPhone runbook](../../runbooks/pwa-iphone.md)).
- **Offline audio memory:** offline playback holds the whole lesson in memory as an object URL; a 60-minute MP3 at 128 kbit/s is about 58 MB. Serving byte ranges from the service worker would avoid this, but Safari's handling of service-worker Range responses for media is inconsistent and needs device testing. The 95 MiB upload limit bounds the worst case.
- **Monitoring limits:**
  - Scheduled workflows in public repositories pause after 60 days without repository activity.
  - Monitoring checks once a day, not continuously.

## Mitigation strategies

- The [production runbook](../../runbooks/production.md) covers deployment, promotion, verification, rollback, restore, token rotation and cost checks. The [onboarding guide](../../runbooks/cloudflare-onboarding.md) covers the one-time account setup.
- Unit tests cover the rendering guards: no placeholder or development authentication can be deployed, names must match the environment, and a dev deployment cannot claim a production hostname.
- Service tokens expire after one year by default. The runbook includes rotating them, and the monitor check fails once the monitor token expires.

## Conditions for revisiting

- More than one person needs to deploy: move Terraform to CI with OIDC-scoped credentials and a reviewed plan.
- Offline memory problems on iPhone: implement and device-test service-worker range responses.
- Storage needs beyond the 2.49 GiB budget, or the other buckets grow: re-plan the quotas with the owner, with billing alerts, before approving paid R2 usage.
