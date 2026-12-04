# Runbook: production operations

Provisioning, deployment, promotion, verification, monitoring, rollback and recovery for the `dev`, `test` and `prod` environments. The design is in [ADR 0010](../architecture/adr/0010-production-release.md). The one-time account setup is in the [onboarding guide](cloudflare-onboarding.md).

> **Approvals.** These steps each need the owner's explicit approval:
>
> - provisioning resources;
> - any `prod` deployment (GitHub also asks for it);
> - uploading real recordings to a deployed environment;
> - `terraform destroy` or a replacement.

## 1. Environments

| Environment | Purpose | Deploys | Data |
| --- | --- | --- | --- |
| `dev` | First deployment of every change, iPhone testing | Manual, or automatic after CI on `main` (`DLS_AUTO_DEPLOY_DEV=true`) | Synthetic lessons only |
| `test` | Release candidate check | Manual, from `main` | Synthetic lessons only |
| `prod` | Daily use | Manual, from `main`, after the owner approves in GitHub | Real lessons |

Each environment has its own D1 database (`dls-<env>`), R2 bucket (`dls-<env>-media`), Access application, service tokens, Worker (`dls-api-<env>`) and GitHub environment.

## 2. Provision an environment (Terraform)

On the owner's machine, with the credentials in `~/.config/danish-listening-studio/cloudflare.env` (see the [onboarding guide](cloudflare-onboarding.md#credential-file)). `scripts/infra/terraform.sh` loads them as environment variables without printing them:

```sh
scripts/infra/terraform.sh check                         # names only: which credentials are set
scripts/infra/terraform.sh status --write-tfvars dev --email <owner email>   # git-ignored tfvars
scripts/infra/terraform.sh dev init
scripts/infra/terraform.sh dev plan -out=tfplan
```

**Review the plan before applying.** It must:

- only create resources named `dls-dev…`;
- never destroy or replace a D1 database or R2 bucket (`prevent_destroy` stops this anyway).

```sh
scripts/infra/terraform.sh dev apply tfplan
scripts/infra/terraform.sh verify dev          # read-only: resources, private bucket, Access policies
scripts/infra/terraform.sh dev plan -detailed-exitcode   # must exit 0: no drift
scripts/infra/terraform.sh backup-state dev    # copy in ~/.config/danish-listening-studio/state-backups (600)
node scripts/deploy/configure-github.mjs dev   # copies outputs to GitHub; prints names only
scripts/infra/terraform.sh push-deploy-token dev   # checks the dls-deploy token, then -> GitHub secret (stdin)
```

`push-deploy-token` first runs `verify-deploy-token`: the token must be active and able to read the account, Workers and D1. It warns if the token can also read R2 or Access, which a deployment does not need.

`verify` checks every resource against the module's intent: the bucket has no r2.dev or custom domain, the owner policy admits only the emails in `terraform.tfvars`, and each service policy admits only its own token. It then probes the hostname without credentials. Before the first deployment that probe reports `WAIT`, because workers.dev answers error 1042 (no Worker) and Access cannot be observed yet.

## 3. Deploy

GitHub: **Actions → Deploy → Run workflow**, choose the environment. Branch `main`.

Or from a terminal:

```sh
gh workflow run deploy.yml -f environment=dev
gh run watch
```

The workflow:

1. refuses commits without a successful CI run on `main`;
2. builds the web app;
3. renders the Wrangler configuration;
4. records the rollback point (job summary);
5. applies D1 migrations;
6. deploys;
7. runs the smoke test;
8. rolls the Worker back automatically if the smoke test fails.

**Promotion:** deploy the same commit to `dev`, then `test`, then `prod`. Each run deploys the commit that `main` points to, so do not merge in between, or dispatch the earlier commit's run again with **Re-run all jobs**.

## 4. Verify (one command)

After every first deployment of an environment, and after any deployment you want to check live:

```sh
scripts/infra/terraform.sh release-check <dev|test|prod>
```

It runs, and stops at the first failure:

1. `verify`: resources, private bucket, Access policies; the Access probe must now PASS.
2. Synthetic lessons (dev and test only; prod is never seeded). Idempotent.
3. `live-check.mjs` with both service tokens:
   - anonymous and forged requests never reach the app;
   - the monitor and uploader permission matrices;
   - the cross-site write guard;
   - the per-file size limit (413), with nothing stored;
   - R2 privacy;
   - the app shell, manifest, service worker, icons and security headers.
4. `configure-github.mjs <env> --enable-monitor`: adds the environment to the daily Monitor.

The service-token secrets go from the Terraform state into the checks' environment only; nothing is printed. The deploy workflow's smoke test runs separately on every deployment (`scripts/deploy/smoke.mjs`).

Manual checks after a first deployment, in a browser: `https://<host>/` asks for your email and a one-time PIN, then the library loads. On an iPhone, run the [PWA runbook](pwa-iphone.md) checklist (dev: done 2026-12-04).

## 5. Release sequence: TEST, then PROD

Each step needs the owner's approval where marked. `<env>` is `test`, then `prod`.

1. **Provision** (approval of the plan): section 2, from `apply` through `push-deploy-token`.
2. **Deploy** (prod: GitHub asks for the owner's approval): `gh workflow run deploy.yml -f environment=<env>`. Deploy the same `main` commit that passed on dev; do not merge in between.
3. **Verify:** `scripts/infra/terraform.sh release-check <env>`.
4. **prod only:**
   - add the first real lessons (see the [daily-use guide](../daily-use.md));
   - open one on the iPhone: sign in, play, download, then play in Airplane Mode.

**Rollback of prod:**

| Situation | Action |
| --- | --- |
| Smoke test fails during the deployment | The workflow has already rolled the Worker back to the recorded version |
| A problem found later | **Workers & Pages → `dls-api-prod` → Deployments → previous version → Rollback**. This takes seconds and leaves data unchanged |

The deploy job summary records the previous Worker version and a D1 bookmark. Data restores (section 8) need the owner's approval.

## 6. Upload real lessons (prod, after approval)

Process and upload in one command; see the [daily-use guide](../daily-use.md):

```sh
scripts/add-lessons.sh --podcast "<podcast name>" <audio files or folders>
```

It processes the files locally (Whisper and OPUS-MT, offline), then runs `scripts/infra/terraform.sh upload prod …`, which takes the uploader token from the state. Upload details and errors: [Cloudflare deployment, step 6](cloudflare-deployment.md#6-upload-processed-lessons).

### Release record

| Date | Commit | Environments | Result |
| --- | --- | --- | --- |
| 2026-12-04 | 64522d6 | dev → test → prod | Migrations 0001–0003 and smoke test passed in each environment. `release-check`: dev 50/50, test 50/50, prod 49/49 (no lessons yet). Each environment refuses the other environments' service tokens. No Terraform drift. Monitor ok for all three |

## 7. Monitoring

- **Daily check** (**Actions → Monitor**, 06:17 UTC):
  - checks health and storage of each configured environment;
  - fails, and GitHub emails you, when an environment is unhealthy or storage reaches 80% of its quota;
  - run it any time with `gh workflow run monitor.yml`.
- **Logs:** **Workers & Pages → `dls-api-<env>` → Observability**. These are structured JSON events with `request_id`, route, status and duration; they contain no transcript text or tokens. A user-facing error shows the request ID to search for.
- **Usage:**
  - **Manage Account → Billing → Billable usage**;
  - the R2 bucket's **Metrics** tab;
  - `GET /api/v1/usage`.
- **Pause risk:** GitHub pauses scheduled workflows after 60 days without repository activity. Re-enable it on the Actions page.

## 8. Rollback and recovery

| Problem | Action |
| --- | --- |
| Smoke test failed | Already rolled back automatically. Fix forward through a pull request |
| Bad release found later | **Workers & Pages → `dls-api-<env>` → Deployments**: pick the previous version and **Rollback**. Or run `npx wrangler rollback <version-id> --config wrangler.<env>.deploy.json` (render the config first). Or redeploy an older commit |
| Faulty migration | Migrations are forward-only. Write a corrective migration and deploy it |
| Corrupted or lost D1 data | D1 Time Travel restores to any minute in the last 7 days (Workers Free), or to the bookmark in the deploy summary. Run `npx wrangler d1 time-travel restore dls-<env> --bookmark <bookmark>` (or `--timestamp`). Changes written after that point are lost, so restore only after approval |
| Lost R2 objects | R2 has no versioning. Lessons are re-uploaded from the local batch outputs, which are the source of truth: `audio-processor upload` is idempotent |
| Lost Terraform state | Restore the latest backup with `scripts/infra/terraform.sh <env> state push <file>`. Without one, `terraform import` each resource |
| Leaked token | Delete it in the dashboard (API token) or run `terraform apply -replace=…service_token.<name>` (service token). Then re-run `configure-github.mjs` |

## 9. Routine maintenance

- **Service tokens** expire one year after creation (`uploader_service_token_duration`). Before then:
  1. run `terraform apply -replace=module.environment.cloudflare_zero_trust_access_service_token.uploader` (and `.monitor`);
  2. run `configure-github.mjs <env>`;
  3. redeploy, so the Worker learns the new client IDs.
- **API tokens:** renew them before their TTL ends, then replace the GitHub secret.
- **Costs:** monthly, run `scripts/infra/terraform.sh usage`. It reads account-wide R2 storage and operations, Workers requests and D1 rows for the month, and warns at 80% of a free allowance. Other projects' buckets are summed, not named. Then check the billing page: every line should read $0.
- **Dependencies:** update them through pull requests only. Deploy to dev and test before prod.
