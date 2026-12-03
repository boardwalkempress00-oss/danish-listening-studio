// Read-only onboarding status of the Cloudflare account, using the dls-terraform API token.
// Run through the wrapper so the token stays in an environment variable:
//
//   scripts/infra/terraform.sh status [--write-tfvars <dev|test|prod> --email <owner email>]
//
// Checks: token active; Zero Trust organization (team domain); One-time PIN login method;
// workers.dev subdomain; existing dls-* resources that could clash. Other buckets and databases
// are counted, never listed or changed. With --write-tfvars it writes the environment's
// git-ignored terraform.tfvars (workers.dev hostname, team domain, owner email).
import { existsSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const ROOT = fileURLToPath(new URL("../../", import.meta.url));
const API = "https://api.cloudflare.com/client/v4";
const EMAIL = /^[^\s@",]{1,64}@[^\s@",]{1,253}\.[^\s@",]+$/;

/** Calls the Cloudflare API; returns {ok, status, result, code} and never throws on HTTP errors. */
async function call(fetch, token, path) {
  const response = await fetch(`${API}${path}`, { headers: { Authorization: `Bearer ${token}` } });
  let body = {};
  try {
    body = await response.json();
  } catch {
    // Non-JSON answer: reported by status.
  }
  return {
    ok: response.ok && body.success !== false,
    status: response.status,
    result: body.result,
    code: body.errors?.[0]?.code,
  };
}

export async function status({ env, fetch = globalThis.fetch }) {
  const token = env.CLOUDFLARE_API_TOKEN;
  const account = env.CLOUDFLARE_ACCOUNT_ID;
  if (!token) throw new Error("CLOUDFLARE_API_TOKEN is not set in the credential file.");
  if (!/^[0-9a-f]{32}$/.test(account ?? "")) throw new Error("CLOUDFLARE_ACCOUNT_ID is not set.");
  const report = { checks: [], teamDomain: null, subdomain: null, otp: false };
  const add = (state, message) => report.checks.push({ state, message });
  const permission = (answer, what, needed) =>
    add(
      "TODO",
      `${what}: HTTP ${answer.status}${answer.code ? ` (code ${answer.code})` : ""}. ${needed}`,
    );

  // User tokens (My Profile → API Tokens) and account-owned tokens verify at different paths.
  let verify = await call(fetch, token, "/user/tokens/verify");
  if (!verify.ok) verify = await call(fetch, token, `/accounts/${account}/tokens/verify`);
  if (verify.ok && verify.result?.status === "active") {
    add("PASS", "dls-terraform token is active");
  } else {
    add(
      "FAIL",
      `token verification failed (HTTP ${verify.status}); recreate or re-paste the token`,
    );
    return report;
  }

  const organization = await call(fetch, token, `/accounts/${account}/access/organizations`);
  if (organization.ok && organization.result?.auth_domain) {
    report.teamDomain = organization.result.auth_domain;
    add("PASS", `Zero Trust organization exists: ${report.teamDomain}`);
  } else if (organization.status === 404 || organization.code === 9999) {
    add("TODO", "Zero Trust is not set up: create the organization (onboarding step 4)");
  } else {
    permission(
      organization,
      "Zero Trust organization",
      "Add 'Access: Organizations, Identity Providers, and Groups: Read' to the token, or set up Zero Trust",
    );
  }

  const providers = await call(fetch, token, `/accounts/${account}/access/identity_providers`);
  if (providers.ok && Array.isArray(providers.result)) {
    report.otp = providers.result.some((provider) => provider.type === "onetimepin");
    add(
      report.otp ? "PASS" : "TODO",
      report.otp
        ? "One-time PIN login method is enabled"
        : "One-time PIN is not enabled (onboarding step 4.2)",
    );
  } else if (report.teamDomain !== null) {
    permission(
      providers,
      "Login methods",
      "Add 'Access: Organizations, Identity Providers, and Groups: Read'",
    );
  }

  const subdomain = await call(fetch, token, `/accounts/${account}/workers/subdomain`);
  if (subdomain.ok && subdomain.result?.subdomain) {
    report.subdomain = subdomain.result.subdomain;
    add("PASS", `workers.dev subdomain: ${report.subdomain}.workers.dev`);
  } else if (subdomain.ok || subdomain.status === 404) {
    add(
      "TODO",
      "No workers.dev subdomain yet: Workers & Pages → choose a subdomain (onboarding step 5)",
    );
  } else {
    permission(subdomain, "workers.dev subdomain", "Add 'Workers Scripts: Read' to the token");
  }

  const buckets = await call(fetch, token, `/accounts/${account}/r2/buckets?per_page=1000`);
  if (buckets.ok) {
    const names = (buckets.result?.buckets ?? []).map((bucket) => bucket.name);
    const ours = names.filter((name) => /^dls-(dev|test|prod)-media$/.test(name));
    add(
      ours.length === 0 ? "PASS" : "WARN",
      `R2: ${names.length} bucket(s) in the account; app buckets already present: ${ours.join(", ") || "none"}`,
    );
  } else {
    permission(buckets, "R2 buckets", "The token needs 'Workers R2 Storage: Edit'");
  }

  const databases = await call(fetch, token, `/accounts/${account}/d1/database?per_page=100`);
  if (databases.ok) {
    const names = (databases.result ?? []).map((database) => database.name);
    const ours = names.filter((name) => /^dls-(dev|test|prod)$/.test(name));
    add(
      ours.length === 0 ? "PASS" : "WARN",
      `D1: ${names.length} database(s); app databases already present: ${ours.join(", ") || "none"}`,
    );
  } else {
    permission(databases, "D1 databases", "The token needs 'D1: Edit'");
  }
  return report;
}

/** terraform.tfvars for `environment` on its workers.dev hostname. */
export function tfvars({ environment, subdomain, teamDomain, email }) {
  if (!["dev", "test", "prod"].includes(environment)) throw new Error("Unknown environment.");
  if (!/^[a-z0-9-]{1,63}$/.test(subdomain ?? "")) throw new Error("workers.dev subdomain unknown.");
  if (!/^[a-z0-9-]+\.cloudflareaccess\.com$/.test(teamDomain ?? "")) {
    throw new Error("Zero Trust team domain unknown.");
  }
  if (!EMAIL.test(email ?? "")) throw new Error("--email must be an email address.");
  return [
    `# Generated by scripts/infra/cloudflare-status.mjs (git-ignored). Not secret; account_id comes`,
    `# from the credential file.`,
    `app_hostname       = "dls-api-${environment}.${subdomain}.workers.dev"`,
    `allowed_emails     = ["${email.toLowerCase()}"]`,
    `access_team_domain = "${teamDomain}"`,
    "",
  ].join("\n");
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? "").href) {
  const option = (name) => {
    const index = process.argv.indexOf(name);
    return index === -1 ? undefined : process.argv[index + 1];
  };
  try {
    const report = await status({ env: process.env });
    for (const { state, message } of report.checks) console.log(`${state.padEnd(5)} ${message}`);
    const environment = option("--write-tfvars");
    if (environment !== undefined) {
      const content = tfvars({
        environment,
        subdomain: report.subdomain,
        teamDomain: report.teamDomain,
        email: option("--email"),
      });
      const path = join(
        ROOT,
        "infrastructure/terraform/environments",
        environment,
        "terraform.tfvars",
      );
      const existed = existsSync(path);
      writeFileSync(path, content, { mode: 0o600 });
      console.log(`${existed ? "Updated" : "Wrote"} ${path}`);
    }
    process.exit(report.checks.some((check) => check.state === "FAIL") ? 1 : 0);
  } catch (error) {
    console.error(`Status check failed: ${error.message}`);
    process.exit(1);
  }
}
