# Security Policy

Danish Listening Studio is a personal application that stores private audio, transcripts and learning data. This policy describes the security principles the project is designed around.

> The controls below are **planned design requirements**. No infrastructure, authentication or CI scanning has been implemented or validated yet.

## Secret management

- Never commit credentials, API tokens, private keys, `.env` files, `.dev.vars` files, `*.tfvars` files or Terraform state. The root [.gitignore](.gitignore) enforces this for known patterns; it is a safety net, not a substitute for care.
- Commit only sanitized templates (`.env.example`, `.dev.vars.example`, `*.tfvars.example`) containing placeholder values.
- Runtime secrets for Workers are stored as Cloudflare Worker secrets, separately per environment.
- CI secrets are stored as GitHub Actions secrets, scoped to GitHub environments (DEV, TEST, PROD) so that PROD secrets are only available to approved PROD deployments.
- Local processor credentials (for authenticated uploads) are kept in a local, git-ignored file or the operating system keychain.
- Rotate any secret that may have been exposed immediately, and treat exposure as an incident.

## Least-privilege access

- Cloudflare API tokens are scoped to the minimum permissions and resources needed for their task (for example, a CI deployment token cannot manage Access policies or DNS unless that job requires it).
- Separate tokens per environment and per purpose (Terraform, Worker deployment, local uploads).
- Worker bindings grant access only to the D1 database and R2 bucket of the same environment.
- GitHub Actions workflows declare minimal `permissions` and use pinned action versions.
- The web client never holds Cloudflare credentials; it talks only to the Worker API.

## Private R2 storage

- R2 buckets are private. Public bucket access and public `r2.dev` URLs are not enabled.
- Audio and transcripts are served only through authenticated Worker routes, or through short-lived signed URLs issued by an authenticated request.
- Object keys must not contain personal or descriptive information that would leak through logs or URLs; opaque identifiers are preferred.

## Cloudflare Access authentication

- All application and API hostnames are protected by Cloudflare Zero Trust Access, with an allow policy limited to the owner's identity.
- The Worker validates the Access JWT (`Cf-Access-Jwt-Assertion`) on every request instead of trusting that traffic passed through Access. Requests without a valid token are rejected.
- Non-interactive clients (the local audio processor, CI end-to-end tests) authenticate with Access service tokens scoped per environment.
- Access session duration is chosen to balance offline PWA use against exposure; the trade-off is documented in [docs/architecture/overview.md](docs/architecture/overview.md#11-offline-pwa-considerations).

## Terraform state protection

- Terraform state may contain sensitive values and is never committed.
- State is stored in a private, access-controlled backend separate per environment. The backend has not been selected yet; candidates must support encryption at rest, access control and, ideally, locking.
- Sensitive variables are marked `sensitive = true` and supplied through environment variables or CI secrets, not committed files.
- Plan output shared in pull requests is reviewed for sensitive values before posting.

## Dependency vulnerability scanning

- All dependencies are pinned and lockfiles committed, so scanning reflects what is actually installed.
- Planned CI gates: lockfile-based vulnerability scanning for npm and Python dependencies, GitHub Actions version pinning, and repository secret scanning. Specific tools will be selected and approved in a later task.
- High or critical vulnerabilities block deployment unless an explicit, documented exception is approved.

## Sensitive data handling

| Data | Classification | Handling |
| --- | --- | --- |
| Source audio | Private; may be copyrighted | Local `data/audio/` (git-ignored) and private R2 only |
| Transcripts and translations | Private derivative content | Local `data/transcripts/` (git-ignored) and private R2 only |
| Learning progress | Personal data | D1 only, per environment |
| Identity (email from Access) | Personal data | Used for authorization; not logged in full |
| Secrets and tokens | Secret | Secret stores only; never logged |

- Structured logs must not contain secrets, tokens, full transcript text or audio content.
- Test fixtures use synthetic or properly licensed data; real personal audio is never used in tests or committed.
- PROD data is not copied to DEV or TEST.

## Audio copyright and personal use

- The application is intended for personal language learning with audio the user owns or is licensed to use.
- Downloaded audio, transcripts and translations are never committed or published. They are stored privately and are not shared with other users.
- The project does not include tools to circumvent DRM or download protected content.
- Generated transcripts and translations of copyrighted audio are derivative works; they remain private and are not redistributed.
- Users are responsible for complying with the terms of the sources they use.

## Vulnerability reporting

This is a personal project without a public user base.

- Do not open a public issue for a suspected vulnerability.
- Once a GitHub repository exists, report privately through GitHub's private vulnerability reporting for the repository (to be enabled when the repository is created).
- Include a description, affected component, reproduction steps and potential impact.
- Reports will be acknowledged as soon as practical; no response-time guarantee is offered.

## Incident response

1. **Contain:** revoke or rotate exposed credentials; disable affected Access policies, tokens or Worker routes.
2. **Assess:** determine what data or resources were exposed, using Cloudflare and GitHub audit logs.
3. **Remediate:** fix the root cause through a reviewed pull request; purge secrets from history if they were committed (destructive history rewrites require explicit approval).
4. **Recover:** restore data from D1 point-in-time restore or re-process from local sources if needed.
5. **Record:** write a short incident note in [docs/runbooks/](docs/runbooks/) covering timeline, impact, cause and follow-up actions.
