# apps/api — Danish Listening Studio API

Cloudflare Worker (Hono, TypeScript) that owns all access to D1 and R2. Design: [ADR 0008](../../docs/architecture/adr/0008-cloudflare-backend-and-ingestion.md). Deployment: [runbook](../../docs/runbooks/cloudflare-deployment.md).

## Endpoints (`/api/v1`)

| Method and path                                    | Role                     | Purpose                                                                         |
| -------------------------------------------------- | ------------------------ | ------------------------------------------------------------------------------- |
| `GET /health`                                      | owner, uploader, monitor | D1 and R2 probe; 503 if degraded                                                |
| `GET /me`                                          | owner, uploader, monitor | Role, email (owner), `user_key`, environment, `dev_auth`                        |
| `GET /usage`                                       | owner, monitor           | Stored bytes and quota                                                          |
| `GET /lessons`, `GET /podcasts`                    | owner                    | Library of `ready` lessons                                                      |
| `GET /lessons/:id`                                 | owner, uploader          | Lesson metadata and ingestion status                                            |
| `PATCH /lessons/:id`                               | owner                    | Edit title and podcast                                                          |
| `DELETE /lessons/:id`                              | owner                    | Deletes R2 objects and D1 rows; needs `X-Confirm-Delete: <id>`; repeatable      |
| `PUT /lessons/:id`                                 | owner, uploader          | Register a lesson (idempotent)                                                  |
| `PUT /lessons/:id/audio`                           | owner, uploader          | Upload audio; SHA-256 verified by R2                                            |
| `PUT /lessons/:id/transcript`                      | owner, uploader          | Upload a bilingual transcript (contract v1, fully translated)                   |
| `PUT /lessons/:id/transcript/verified`             | owner, uploader          | Pending lessons only: transcript verified before publication (ADR 0013)         |
| `POST /lessons/:id/complete`                       | owner, uploader          | Re-verify the objects, mark `ready`                                             |
| `GET`/`HEAD /lessons/:id/audio`                    | owner                    | Audio with single-range `206`/`416`, ETag, `If-Range`                           |
| `GET /lessons/:id/transcript`                      | owner                    | Bilingual transcript: the correction if any; `?version=original` for the AI one |
| `PUT /lessons/:id/transcript/edit`                 | owner                    | Save a corrected transcript; needs `If-Match: "<sha256>"` (412 if stale)        |
| `GET /translation/check`                           | owner, monitor           | Translate a fixed invented sentence with Workers AI (release check)             |
| `DELETE /lessons/:id/transcript/edit`              | owner                    | Restore the AI transcript; needs `If-Match`                                     |
| `GET /progress`, `GET`/`PUT /lessons/:id/progress` | owner                    | Playback progress, last write by client time wins                               |
| `GET /vocabulary`, `PUT`/`DELETE /vocabulary/:id`  | owner                    | Vocabulary entries (client UUIDs) with optional sentence context                |

Transcript corrections ([ADR 0011](../../docs/architecture/adr/0011-transcript-corrections.md)) are stored next to the uploaded transcript, which is never modified; `lesson.transcript.sha256` names the served version and `transcript.edited` says whether it is a correction.

Every request needs a valid Cloudflare Access JWT (`Cf-Access-Jwt-Assertion`); state-changing requests also need `X-DLS-Client`. Errors have the shape `{"error":{"code","message","request_id","details?"}}` with a stable `code` (see `src/errors.ts`). Logs are JSON lines without tokens or transcript text.

### Identity, development authentication and vocabulary context

- `GET /me` returns `{role, email, user_key, environment, dev_auth}`. `email` is null for the uploader. `user_key` is the first 16 hex digits of SHA-256 of the principal's subject; the web app namespaces offline storage with it.
- **Development authentication (local only).** When `ENVIRONMENT` is `local` and the variable `DEV_AUTH_EMAIL` holds an email, every `/api/v1` request is authenticated as that owner (lowercased) without a JWT; `X-DLS-Client` is still required on state-changing requests and request logs carry `dev_auth: true`. It fails closed: with `DEV_AUTH_EMAIL` set in any other environment the Worker answers every API request with 500 `internal_error`. The variable is never in `wrangler.jsonc` (a Node test enforces this); `npm start` passes it with `wrangler dev --var`. See the [local development runbook](../../docs/runbooks/local-development.md).
- **Vocabulary context.** `PUT /vocabulary/:id` accepts optional `context_da` (the Danish sentence the word came from) and `context_en` (its machine translation), each a string of at most 2000 characters or null; `english` stays the learner's own meaning. Migration `0002_vocabulary_context.sql` adds the columns.
- **Vocabulary deletions are final.** `DELETE /vocabulary/:id` removes the entry and records a tombstone (migration `0003_vocabulary_deletions.sql`). A later `PUT` to that ID, for example from a device that edited the entry offline, returns 410 `gone`; clients then drop their copy.
- **Monitor role.** Service tokens listed in `MONITOR_CLIENT_IDS` may call only `/health`, `/usage` and `/me`. The deployment smoke test and the daily monitor use them.

## Static web app

The Worker also serves the web app (`apps/web/dist`) as [Workers static assets](https://developers.cloudflare.com/workers/static-assets/) with single-page-application fallback; only `/api/*` runs the Worker first. `assets` is set at the top level and inherited by every environment. When `apps/web/dist` does not exist, `npm run build -w apps/api` bundles with an empty placeholder directory.

## Configuration

Bindings `DB` (D1) and `MEDIA` (R2) and the variables in `wrangler.jsonc` (`ACCESS_TEAM_DOMAIN`, `ACCESS_AUD`, `ALLOWED_EMAILS`, `UPLOADER_CLIENT_IDS`, `MONITOR_CLIENT_IDS`, size and quota limits). The top-level configuration is for local tests only. `env.dev`, `env.test` and `env.prod` contain placeholders; the Deploy workflow fills them from Terraform outputs with `scripts/deploy/render-wrangler.mjs`. The Worker fails closed while any value is missing.

## Development

```sh
npm ci                     # repository root
npm test                   # Vitest in workerd with emulated D1 and R2, plus Node config checks
npm start                  # repository root: local environment, see the runbook
npm run typecheck
npx biome ci .
npm run build -w apps/api  # wrangler deploy --dry-run bundle into dist/
```

Schema changes go in a new file in `migrations/`; migrations are forward-only.
