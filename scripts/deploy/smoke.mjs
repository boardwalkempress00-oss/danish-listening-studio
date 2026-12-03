// Post-deployment smoke test of one environment, using the read-only monitor service token.
//
//   DLS_MONITOR_CLIENT_ID=… DLS_MONITOR_CLIENT_SECRET=… \
//     node scripts/deploy/smoke.mjs --url https://<host> --environment dev [--version <v>]
//
// Checks that HTTPS is used, that Cloudflare Access blocks anonymous requests to both the API
// and the web app, that the Worker reports healthy D1 and R2 with the expected environment and
// version, that the monitor token cannot read private data, and that the web app shell and
// PWA files are served. Retries while a new deployment propagates.
import { pathToFileURL } from "node:url";
import { USER_AGENT } from "../lib/http.mjs";

const ANONYMOUS_BLOCKED = new Set([301, 302, 303, 307, 308, 401, 403]);

export class SmokeError extends Error {}

function expect(condition, message) {
  if (!condition) throw new SmokeError(message);
}

/** Runs every check once; throws SmokeError on the first failure. */
export async function checkOnce({ url, environment, version, credentials, fetch }) {
  const base = new URL(url);
  expect(base.protocol === "https:", `The URL must use HTTPS: ${base.origin}`);
  const authed = {
    "CF-Access-Client-Id": credentials.clientId,
    "CF-Access-Client-Secret": credentials.clientSecret,
  };
  const get = (path, headers = {}) =>
    fetch(new URL(path, base), {
      headers: { "User-Agent": USER_AGENT, ...headers },
      redirect: "manual",
      cache: "no-store",
    });

  for (const path of ["/api/v1/health", "/"]) {
    const response = await get(path);
    expect(
      ANONYMOUS_BLOCKED.has(response.status),
      `Anonymous GET ${path} must be blocked by Access, got HTTP ${response.status}.`,
    );
    if (response.status < 400) {
      const location = response.headers.get("location") ?? "";
      expect(
        /\.cloudflareaccess\.com\//.test(location) || location.includes("/cdn-cgi/access/"),
        `Anonymous GET ${path} redirected somewhere other than Access.`,
      );
    }
  }

  const health = await get("/api/v1/health", authed);
  expect(
    health.status === 200,
    `GET /api/v1/health with the monitor token: HTTP ${health.status}.`,
  );
  const body = await health.json();
  expect(body.status === "ok", `Health status is ${body.status}.`);
  expect(body.checks?.database === true, "D1 check failed.");
  expect(body.checks?.storage === true, "R2 check failed.");
  expect(body.environment === environment, `Environment is ${body.environment}.`);
  if (version !== undefined) {
    expect(body.version === version, `Version is ${body.version}, expected ${version}.`);
  }

  const me = await (await get("/api/v1/me", authed)).json();
  expect(me.role === "monitor", `The monitor token is recognized as ${me.role}.`);
  for (const path of ["/api/v1/lessons", "/api/v1/vocabulary"]) {
    const response = await get(path, authed);
    expect(response.status === 403, `The monitor token must not read ${path}: ${response.status}.`);
  }

  const shell = await get("/", authed);
  expect(shell.status === 200, `GET / (web app): HTTP ${shell.status}.`);
  const html = await shell.text();
  expect(html.includes('rel="manifest"'), "The web app shell has no manifest link.");
  for (const path of ["/manifest.webmanifest", "/sw.js", "/icons/apple-touch-icon.png"]) {
    const response = await get(path, authed);
    expect(response.status === 200, `GET ${path}: HTTP ${response.status}.`);
  }
  return body;
}

/** Retries `checkOnce` until it passes or the attempts run out. */
export async function smoke(options) {
  // About 3 minutes: a new custom domain needs time for its certificate and routing.
  const { attempts = 20, delayMs = 9_000, log = console.log } = options;
  let last;
  for (let attempt = 1; attempt <= attempts; attempt += 1) {
    try {
      const health = await checkOnce(options);
      log(`Smoke test passed (${health.environment} ${health.version}).`);
      return health;
    } catch (error) {
      last = error;
      log(`Attempt ${attempt}/${attempts}: ${error.message}`);
      if (attempt < attempts) await new Promise((resolve) => setTimeout(resolve, delayMs));
    }
  }
  throw last;
}

export function parseArgs(argv) {
  const options = {};
  for (let index = 0; index < argv.length; index += 2) {
    const [key, value] = [argv[index], argv[index + 1]];
    if (!["--url", "--environment", "--version"].includes(key) || value === undefined) {
      throw new Error("Usage: smoke.mjs --url https://<host> --environment <env> [--version <v>]");
    }
    options[key.slice(2)] = value;
  }
  if (options.url === undefined || options.environment === undefined) {
    throw new Error("--url and --environment are required.");
  }
  return options;
}

export function credentialsFrom(env) {
  const clientId = env.DLS_MONITOR_CLIENT_ID ?? "";
  const clientSecret = env.DLS_MONITOR_CLIENT_SECRET ?? "";
  if (clientId.length === 0 || clientSecret.length === 0) {
    throw new Error("Set DLS_MONITOR_CLIENT_ID and DLS_MONITOR_CLIENT_SECRET.");
  }
  return { clientId, clientSecret };
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? "").href) {
  try {
    const args = parseArgs(process.argv.slice(2));
    await smoke({ ...args, credentials: credentialsFrom(process.env), fetch: globalThis.fetch });
  } catch (error) {
    console.error(`Smoke test failed: ${error.message}`);
    process.exit(1);
  }
}
