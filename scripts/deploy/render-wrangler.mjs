// Renders the Wrangler configuration of one deployed environment (dev, test or prod) from the
// template in apps/api/wrangler.jsonc and the environment's Terraform outputs, supplied as
// environment variables (GitHub environment variables and secrets in CI, see
// configure-github.mjs). Writes apps/api/wrangler.<env>.deploy.json (git-ignored).
//
//   node scripts/deploy/render-wrangler.mjs <dev|test|prod>
//
// The output is never printed: it contains the allowed email addresses.
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { parseJsonc } from "../lib/jsonc.mjs";

const ROOT = fileURLToPath(new URL("../../", import.meta.url));
export const API_DIR = join(ROOT, "apps/api");
export const ENVIRONMENTS = ["dev", "test", "prod"];

/** Environment variable → description; every one is required. */
export const INPUTS = {
  CLOUDFLARE_ACCOUNT_ID: "Cloudflare account ID (terraform output account_id)",
  DLS_APP_HOSTNAME: "hostname protected by Access (terraform output app_hostname)",
  DLS_D1_DATABASE_ID: "D1 database ID (terraform output d1_database_id)",
  DLS_ACCESS_TEAM_DOMAIN: "Zero Trust team domain (terraform output access_team_domain)",
  DLS_ACCESS_AUD: "Access application AUD (terraform output access_application_aud)",
  DLS_UPLOADER_CLIENT_IDS: "uploader service token client ID",
  DLS_MONITOR_CLIENT_IDS: "monitor service token client ID",
  DLS_ALLOWED_EMAILS: "owner email address(es), comma-separated (secret)",
  DLS_APP_VERSION: "version reported by /health, e.g. 0.1.0+<commit>",
};

const ACCOUNT_ID = /^[0-9a-f]{32}$/;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const HOSTNAME = /^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/;
const TEAM_DOMAIN = /^[a-z0-9][a-z0-9-]{0,62}\.cloudflareaccess\.com$/;
const EMAIL = /^[^\s@,]{1,64}@[^\s@,]{1,253}\.[^\s@,]+$/;
const CLIENT_ID = /^[0-9a-f]{32}\.access$/;
const VERSION = /^[0-9A-Za-z.+_-]{1,64}$/;

function fail(message) {
  throw new Error(message);
}

/** Validates the inputs; throws one error listing every problem (values are never echoed). */
export function validateInputs(environment, values) {
  const problems = [];
  if (!ENVIRONMENTS.includes(environment)) {
    problems.push(`environment must be one of ${ENVIRONMENTS.join(", ")}`);
  }
  for (const [name, description] of Object.entries(INPUTS)) {
    const value = (values[name] ?? "").trim();
    if (value.length === 0 || value.startsWith("REPLACE")) {
      problems.push(`${name} is missing: ${description}`);
    }
  }
  const check = (name, valid, rule) => {
    const value = (values[name] ?? "").trim();
    if (value.length > 0 && !value.startsWith("REPLACE") && !valid(value)) {
      problems.push(`${name} is invalid: ${rule}`);
    }
  };
  const list = (value) => value.split(",").map((item) => item.trim());
  check("CLOUDFLARE_ACCOUNT_ID", (v) => ACCOUNT_ID.test(v), "32 lowercase hex characters");
  check("DLS_APP_HOSTNAME", (v) => HOSTNAME.test(v), "a lowercase hostname without scheme");
  check(
    "DLS_APP_HOSTNAME",
    (v) => environment === "prod" || v.includes(environment),
    `a ${environment} hostname must contain "${environment}"`,
  );
  check(
    "DLS_APP_HOSTNAME",
    (v) => !v.endsWith(".workers.dev") || v.startsWith(`dls-api-${environment}.`),
    `a workers.dev hostname must be dls-api-${environment}.<subdomain>.workers.dev`,
  );
  check("DLS_D1_DATABASE_ID", (v) => UUID.test(v), "a UUID");
  check("DLS_ACCESS_TEAM_DOMAIN", (v) => TEAM_DOMAIN.test(v), "<team>.cloudflareaccess.com");
  check("DLS_ACCESS_AUD", (v) => /^[0-9a-f]{64}$/.test(v), "64 lowercase hex characters");
  check(
    "DLS_UPLOADER_CLIENT_IDS",
    (v) => list(v).every((id) => CLIENT_ID.test(id)),
    "<32 hex>.access, comma-separated",
  );
  check(
    "DLS_MONITOR_CLIENT_IDS",
    (v) => list(v).every((id) => CLIENT_ID.test(id)),
    "<32 hex>.access, comma-separated",
  );
  check(
    "DLS_ALLOWED_EMAILS",
    (v) => list(v).every((email) => EMAIL.test(email)),
    "email addresses, comma-separated",
  );
  check("DLS_APP_VERSION", (v) => VERSION.test(v), "letters, digits and . + _ -");
  if (problems.length > 0) {
    fail(`Cannot render the ${environment} configuration:\n  - ${problems.join("\n  - ")}`);
  }
}

/** Builds the flat Wrangler configuration of `environment` from the template and inputs. */
export function renderConfig(template, environment, values) {
  validateInputs(environment, values);
  const scoped = template.env?.[environment] ?? fail(`wrangler.jsonc has no env.${environment}`);
  const { env: _environments, ...base } = template;
  const value = (name) => values[name].trim();
  const hostname = value("DLS_APP_HOSTNAME");
  const onWorkersDev = hostname.endsWith(".workers.dev");
  const config = {
    ...base,
    ...scoped,
    account_id: value("CLOUDFLARE_ACCOUNT_ID"),
    // A workers.dev hostname needs workers.dev enabled; otherwise the Worker is reachable only
    // through its custom domain. Preview URLs stay off: Access protects only the app hostname.
    workers_dev: onWorkersDev,
    preview_urls: false,
    d1_databases: scoped.d1_databases.map((database) => ({
      ...database,
      database_id: value("DLS_D1_DATABASE_ID"),
    })),
    vars: {
      ...scoped.vars,
      ENVIRONMENT: environment,
      APP_VERSION: value("DLS_APP_VERSION"),
      ACCESS_TEAM_DOMAIN: value("DLS_ACCESS_TEAM_DOMAIN"),
      ACCESS_AUD: value("DLS_ACCESS_AUD"),
      ALLOWED_EMAILS: value("DLS_ALLOWED_EMAILS"),
      UPLOADER_CLIENT_IDS: value("DLS_UPLOADER_CLIENT_IDS"),
      MONITOR_CLIENT_IDS: value("DLS_MONITOR_CLIENT_IDS"),
    },
  };
  if (onWorkersDev) {
    delete config.routes;
  } else {
    config.routes = [{ pattern: hostname, custom_domain: true }];
  }
  assertSafe(config, environment);
  return config;
}

/** Final guards on the rendered configuration. */
export function assertSafe(config, environment) {
  const text = JSON.stringify(config);
  if (text.includes("REPLACE")) fail("The rendered configuration still contains a placeholder.");
  if (text.includes("DEV_AUTH_EMAIL")) fail("Development authentication must never be deployed.");
  if (config.name !== `dls-api-${environment}`) fail(`Unexpected Worker name ${config.name}.`);
  if (config.vars.ENVIRONMENT !== environment) fail("ENVIRONMENT does not match.");
  if (config.preview_urls !== false) fail("Preview URLs must stay disabled.");
  const database = config.d1_databases?.[0];
  if (database?.database_name !== `dls-${environment}`) fail("Unexpected D1 database name.");
  const bucket = config.r2_buckets?.[0];
  if (bucket?.bucket_name !== `dls-${environment}-media`) fail("Unexpected R2 bucket name.");
  if (config.ai?.binding !== "AI") fail("The Workers AI binding (translation) is missing.");
  if (!/^[1-9][0-9]*$/.test(config.vars.MAX_TRANSLATION_CHARACTERS_PER_DAY ?? "")) {
    fail("MAX_TRANSLATION_CHARACTERS_PER_DAY must be a positive integer.");
  }
}

export function outputPath(environment) {
  return join(API_DIR, `wrangler.${environment}.deploy.json`);
}

export function main(argv = process.argv.slice(2), values = process.env) {
  const environment = argv[0] ?? "";
  const template = parseJsonc(readFileSync(join(API_DIR, "wrangler.jsonc"), "utf8"));
  const config = renderConfig(template, environment, values);
  const path = outputPath(environment);
  writeFileSync(path, `${JSON.stringify(config, null, 2)}\n`, { mode: 0o600 });
  const target = config.workers_dev ? "workers.dev" : "custom domain";
  console.log(`Rendered ${path} (${environment}, ${target}).`);
  return path;
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? "").href) {
  try {
    main();
  } catch (error) {
    console.error(error.message);
    process.exit(1);
  }
}
