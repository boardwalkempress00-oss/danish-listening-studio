// Ingests the synthetic lessons into a running local API through the real ingestion protocol
// (register, audio, transcript, complete). Idempotent: ready lessons are skipped and
// interrupted ingestions resume. Relies on local development authentication (DEV_AUTH_EMAIL),
// so it only talks to loopback addresses.
//
//   node scripts/local/seed.mjs [--api http://127.0.0.1:8787]
import { pathToFileURL } from "node:url";
import { USER_AGENT } from "../lib/http.mjs";
import { syntheticLessons } from "./synthetic.mjs";

export { send };
export const DEFAULT_API = "http://127.0.0.1:8787";
const CLIENT = { "X-DLS-Client": "local-seed" };
const LOOPBACK = new Set(["127.0.0.1", "localhost", "[::1]"]);

/** The API origin; refuses anything but a loopback http(s) URL. */
export function apiOrigin(value) {
  const url = new URL(value);
  if (!["http:", "https:"].includes(url.protocol) || !LOOPBACK.has(url.hostname)) {
    throw new Error(`The seed only talks to a local API (127.0.0.1, localhost or ::1): ${value}`);
  }
  return url.origin;
}

async function send(api, method, path, { body, type, auth = {} } = {}) {
  const headers = { ...CLIENT, ...auth, "User-Agent": USER_AGENT, Accept: "application/json" };
  if (type !== undefined) headers["Content-Type"] = type;
  // redirect: "manual" — an Access login redirect is a failure, never followed.
  const response = await fetch(`${api}/api/v1${path}`, {
    method,
    headers,
    body,
    redirect: "manual",
  });
  const text = await response.text();
  let data = {};
  try {
    data = text.length > 0 ? JSON.parse(text) : {};
  } catch {
    // Non-JSON answers are reported below by status.
  }
  if (!response.ok) {
    const code = data.error?.code ?? "unknown";
    throw new Error(
      `${method} ${path}: HTTP ${response.status} ${code}: ${data.error?.message ?? ""}`,
    );
  }
  return data;
}

/**
 * Ingests `lessons` into `api`; returns one {id, title, status} per lesson. `auth` holds extra
 * headers (the uploader service token for a deployed environment, see deploy/seed-synthetic).
 */
export async function seed(api, lessons, log = console.log, auth = {}) {
  const results = [];
  for (const lesson of lessons) {
    const base = `/lessons/${lesson.id}`;
    const { title } = lesson.registration;
    let state = await send(api, "PUT", base, {
      body: JSON.stringify(lesson.registration),
      type: "application/json",
      auth,
    });
    if (state.status === "ready") {
      log(`  ${title}: already ready`);
      results.push({ id: lesson.id, title, status: "skipped" });
      continue;
    }
    if (state.audio?.uploaded !== true) {
      state = await send(api, "PUT", `${base}/audio`, {
        body: lesson.wav,
        type: "audio/wav",
        auth,
      });
    }
    if (state.transcript?.uploaded !== true) {
      await send(api, "PUT", `${base}/transcript`, {
        body: lesson.transcriptBytes,
        type: "application/json",
        auth,
      });
    }
    const final = await send(api, "POST", `${base}/complete`, { auth });
    if (final.status !== "ready") {
      throw new Error(`${title}: the API did not publish the lesson`);
    }
    log(`  ${title}: ingested`);
    results.push({ id: lesson.id, title, status: "ingested" });
  }
  return results;
}

/** Seeds the synthetic lessons into the API given by `--api` (default 127.0.0.1:8787). */
export async function main(argv = process.argv.slice(2)) {
  const index = argv.indexOf("--api");
  const api = apiOrigin(index === -1 ? DEFAULT_API : (argv[index + 1] ?? ""));
  console.log(`Seeding synthetic lessons into ${api}`);
  return seed(api, await syntheticLessons());
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? "").href) {
  main().catch((error) => {
    console.error(`Seed failed: ${error.message}`);
    process.exit(1);
  });
}
