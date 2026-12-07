// Local development environment: builds the web app, applies the D1 migrations to the local
// (emulated) database, starts the Worker with local development authentication on
// 127.0.0.1:8787, seeds the synthetic lessons and keeps running until interrupted.
//
//   npm start                 # build apps/web, serve everything from http://127.0.0.1:8787
//   npm start -- --no-build   # reuse the existing apps/web/dist (or none)
//   npm start -- --hmr        # also run Vite with hot reload on http://127.0.0.1:5173
//
// Local data persists in apps/api/.wrangler/state (git-ignored); `npm run local:reset` clears it.
//
// For isolated runs (the end-to-end tests), DLS_LOCAL_PORT and DLS_LOCAL_STATE select another
// port and another state directory, leaving the everyday local data untouched.
import { spawn, spawnSync } from "node:child_process";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { seed } from "./seed.mjs";
import { syntheticLessons } from "./synthetic.mjs";

const ROOT = fileURLToPath(new URL("../../", import.meta.url));
const API_DIR = join(ROOT, "apps/api");
const WEB_DIR = join(ROOT, "apps/web");
const WEB_DIST = join(WEB_DIR, "dist");
const WRANGLER = join(ROOT, "node_modules/wrangler/bin/wrangler.js");
const HOST = "127.0.0.1";
const PORT = port(process.env.DLS_LOCAL_PORT ?? "8787");
/** Wrangler's local D1 and R2 state; undefined means Wrangler's default (.wrangler/state). */
const STATE = process.env.DLS_LOCAL_STATE;
const API = `http://${HOST}:${PORT}`;
const VITE = "http://127.0.0.1:5173";
/** Local identity only: the Worker refuses to start serving with it outside ENVIRONMENT=local. */
const DEV_EMAIL = "learner@localhost";
const NPM = process.platform === "win32" ? "npm.cmd" : "npm";

function port(value) {
  const number = Number(value);
  if (!Number.isInteger(number) || number < 1024 || number > 65535) {
    throw new Error(`DLS_LOCAL_PORT must be a port number from 1024 to 65535: ${value}`);
  }
  return number;
}

const persist = STATE === undefined || STATE === "" ? [] : ["--persist-to", STATE];

const args = new Set(process.argv.slice(2));
const unknown = [...args].filter((arg) => !["--no-build", "--hmr"].includes(arg));
if (unknown.length > 0) {
  console.error(`Unknown option(s): ${unknown.join(", ")}. Use --no-build and/or --hmr.`);
  process.exit(2);
}

const children = [];
let placeholder = null;
let stopping = false;

function run(command, commandArgs, cwd) {
  const result = spawnSync(command, commandArgs, { cwd, stdio: "inherit" });
  if (result.status !== 0) {
    throw new Error(`${[command, ...commandArgs].join(" ")} failed`);
  }
}

/** Starts a long-running child in its own process group, so that stopping it stops its tree. */
function start(name, command, commandArgs, cwd) {
  const child = spawn(command, commandArgs, { cwd, stdio: "inherit", detached: true });
  child.on("exit", (code, signal) => {
    if (!stopping) {
      console.error(`${name} exited (${signal ?? code}); stopping.`);
      void stop(1);
    }
  });
  children.push(child);
  return child;
}

function signalGroup(child, signal) {
  try {
    process.kill(-child.pid, signal);
  } catch {
    // Already gone.
  }
}

async function stop(code) {
  if (stopping) return;
  stopping = true;
  const running = children.filter((child) => child.exitCode === null && child.signalCode === null);
  const exited = running.map((child) => new Promise((resolve) => child.once("exit", resolve)));
  for (const child of running) signalGroup(child, "SIGTERM");
  const timeout = setTimeout(() => {
    for (const child of running) signalGroup(child, "SIGKILL");
  }, 5000);
  await Promise.all(exited);
  clearTimeout(timeout);
  if (placeholder !== null) rmSync(placeholder, { recursive: true, force: true });
  process.exit(code);
}

for (const signal of ["SIGINT", "SIGTERM", "SIGHUP"]) {
  process.on(signal, () => {
    console.log(`\nReceived ${signal}; stopping the local environment.`);
    void stop(0);
  });
}

async function reachable(url) {
  try {
    const response = await fetch(url, { signal: AbortSignal.timeout(2000) });
    return response.status;
  } catch {
    return null;
  }
}

async function waitForHealth(timeoutMs = 90_000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (stopping) return;
    if ((await reachable(`${API}/api/v1/health`)) === 200) return;
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  throw new Error(`The API did not become healthy at ${API} within ${timeoutMs / 1000} s.`);
}

async function main() {
  if ((await reachable(`${API}/api/v1/health`)) !== null) {
    throw new Error(`Port ${PORT} is already in use; stop the other server first.`);
  }
  const webExists = existsSync(join(WEB_DIR, "package.json"));
  if (!webExists) {
    console.log("apps/web does not exist yet; serving the API only.");
  } else if (args.has("--no-build")) {
    console.log("Skipping the web build (--no-build).");
  } else {
    console.log("Building the web app...");
    run(NPM, ["run", "build", "-w", "apps/web"], ROOT);
  }

  console.log("Applying D1 migrations to the local database...");
  run(
    process.execPath,
    [WRANGLER, "d1", "migrations", "apply", "DB", "--local", ...persist],
    API_DIR,
  );

  const devArgs = [
    WRANGLER,
    "dev",
    "--ip",
    HOST,
    "--port",
    String(PORT),
    "--var",
    `DEV_AUTH_EMAIL:${DEV_EMAIL}`,
    // Workers AI is not available locally: corrected sentences get stand-in "[EN] …" English.
    "--var",
    "DEV_FAKE_TRANSLATION:1",
    "--show-interactive-dev-session=false",
    ...persist,
  ];
  if (!existsSync(WEB_DIST)) {
    placeholder = mkdtempSync(join(tmpdir(), "dls-assets-"));
    devArgs.push("--assets", placeholder);
    console.log("apps/web/dist does not exist; serving the API with no web app.");
  }
  start("wrangler dev", process.execPath, devArgs, API_DIR);
  await waitForHealth();

  console.log("Seeding synthetic lessons...");
  await seed(API, await syntheticLessons());

  if (args.has("--hmr") && webExists) {
    start("vite", NPM, ["run", "dev", "-w", "apps/web"], ROOT);
    console.log(`\nOpen ${VITE} (Vite with hot reload; /api is proxied to ${API}).`);
  } else {
    console.log(`\nOpen ${API}`);
  }
  console.log(`Signed in as ${DEV_EMAIL} (local development authentication). Ctrl+C stops.`);
}

main().catch((error) => {
  console.error(`npm start failed: ${error.message}`);
  void stop(1);
});
