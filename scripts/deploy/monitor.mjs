// Scheduled health and cost check of one deployed environment (monitor service token).
//
//   DLS_MONITOR_CLIENT_ID=… DLS_MONITOR_CLIENT_SECRET=… \
//     node scripts/deploy/monitor.mjs --url https://<host> --environment prod
//
// Fails (so GitHub notifies the repository owner) when the environment is unhealthy or its
// stored audio reaches 80% of MAX_STORAGE_BYTES. The quotas of dev, test and prod add up to
// less than the R2 free tier, so staying under every quota keeps R2 storage free.
import { pathToFileURL } from "node:url";
import { USER_AGENT } from "../lib/http.mjs";
import { credentialsFrom, parseArgs } from "./smoke.mjs";

export const WARN_FRACTION = 0.8;

export async function monitor({ url, environment, credentials, fetch, log = console.log }) {
  const headers = {
    "User-Agent": USER_AGENT,
    "CF-Access-Client-Id": credentials.clientId,
    "CF-Access-Client-Secret": credentials.clientSecret,
  };
  const get = async (path) => {
    const response = await fetch(new URL(path, url), { headers, redirect: "manual" });
    if (response.status !== 200 && response.status !== 503) {
      throw new Error(`GET ${path}: HTTP ${response.status}`);
    }
    return response.json();
  };
  const problems = [];
  const health = await get("/api/v1/health");
  if (health.status !== "ok") {
    problems.push(
      `unhealthy: database=${health.checks?.database} storage=${health.checks?.storage}`,
    );
  }
  if (health.environment !== environment) {
    problems.push(`answers as ${health.environment}, expected ${environment}`);
  }
  const usage = await get("/api/v1/usage");
  const fraction = usage.quota_bytes > 0 ? usage.stored_bytes / usage.quota_bytes : 1;
  const percent = (fraction * 100).toFixed(1);
  log(
    `${environment}: ${health.status}, version ${health.version}, ${usage.lessons} lesson(s), ` +
      `${(usage.stored_bytes / 2 ** 20).toFixed(1)} MiB of ${(usage.quota_bytes / 2 ** 30).toFixed(1)} GiB (${percent}%)`,
  );
  if (fraction >= WARN_FRACTION) {
    problems.push(
      `storage at ${percent}% of the quota: delete lessons before uploading more (R2 free tier)`,
    );
  }
  if (problems.length > 0) {
    throw new Error(`${environment}: ${problems.join("; ")}`);
  }
  return { health, usage, fraction };
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? "").href) {
  try {
    const { url, environment } = parseArgs(process.argv.slice(2));
    await monitor({ url, environment, credentials: credentialsFrom(process.env), fetch });
  } catch (error) {
    console.error(`Monitoring check failed: ${error.message}`);
    process.exit(1);
  }
}
