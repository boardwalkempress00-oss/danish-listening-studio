# Runbook: local development environment

Runs the complete app (Worker API, emulated D1 and R2, and the web app) on this machine, with no Cloudflare account and no credentials. Everything stays on `127.0.0.1`.

## Start

```sh
npm ci            # once, at the repository root
npm start         # build apps/web, migrate, start, seed; then open http://127.0.0.1:8787
```

`npm start`:

1. builds the web app (`npm run build -w apps/web`);
2. applies the D1 migrations to the local database (`wrangler d1 migrations apply DB --local`);
3. starts `wrangler dev` on `127.0.0.1:8787` with the top-level (`ENVIRONMENT=local`) configuration and local development authentication (`--var DEV_AUTH_EMAIL:learner@localhost`);
4. waits for `/api/v1/health` and seeds three synthetic lessons (sine tones timed to Danish sentences, including a zero-duration word, a 6 s pause and a 30 ms segment overlap);
5. prints the URL and runs until Ctrl+C, which stops every child process.

| Option        | Effect                                                                              |
| ------------- | ----------------------------------------------------------------------------------- |
| `--no-build`  | Reuse the existing `apps/web/dist` (without one, only the API is served)            |
| `--hmr`       | Also run Vite with hot reload; open `http://127.0.0.1:5173` (it proxies `/api`)     |

Pass options after `--`, for example `npm start -- --no-build --hmr`. `npm run local:seed` re-seeds a running server.

The end-to-end tests (`npm run e2e -w apps/web`) start their own stack on port 8788 with separate state in `apps/api/.wrangler/e2e-state`. They never change the data of a running `npm start`. The environment variables `DLS_LOCAL_PORT` and `DLS_LOCAL_STATE` select the port and state directory.

## Local data and reset

Lessons, progress and vocabulary persist in `apps/api/.wrangler/state` (git-ignored) across restarts. To start from scratch, stop `npm start`, then:

```sh
npm run local:reset   # deletes apps/api/.wrangler/state only; the next npm start reseeds
```

## Import a privately processed real lesson

Process the recording with the local pipeline (`audio-processor batch`, see the [bilingual batch runbook](bilingual-batch.md)), then upload it to the local API. No service token is needed for a loopback URL, and the audio and transcript never leave this machine:

```sh
cd tools/audio-processor
uv run audio-processor upload ~/Danish/episode.mp3 -o ~/Danish/out --api-url http://127.0.0.1:8787
```

Audio files above 95 MiB are refused: convert the source to MP3 or M4A **before** running `batch`, because the lesson identity and transcript timestamps belong to that exact file.

## Security

- Development authentication signs every request in as the owner. It works only when `ENVIRONMENT` is `local` and the request is addressed to a loopback host (`127.0.0.1`, `localhost`, `[::1]`); the Worker refuses to serve if `DEV_AUTH_EMAIL` is set anywhere else, and `wrangler.jsonc` must never define it.
- Never bind the development server to `0.0.0.0` or a LAN address (`--ip`) while development authentication is on: anyone on the network would have full access to your lessons. To test on an iPhone, use a deployed `dev` environment behind Cloudflare Access instead.
