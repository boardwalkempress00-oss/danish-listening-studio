// Read-only verification of a provisioned environment against what the Terraform module intends.
// Run through the wrapper so the dls-terraform token stays in an environment variable:
//
//   scripts/infra/terraform.sh verify <dev|test|prod>
//
// Checks, by API: D1 database (read replication off); R2 bucket (Standard; r2.dev domain disabled;
// no custom domain); Access application (hostname, self-hosted, cookies, 401 for services, exactly
// the three dls-<env> policies); owner policy admits only the emails in terraform.tfvars; service
// policies admit only their own token; service tokens exist with an expiry. Then, unauthenticated
// HTTP: the hostname must answer with an Access login (never the Worker), and a wrong service token
// must get 401. Prints names and states only: never tokens, client IDs or secrets.
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { USER_AGENT } from "../lib/http.mjs";

const ROOT = fileURLToPath(new URL("../../", import.meta.url));
const API = "https://api.cloudflare.com/client/v4";

/** Reads app_hostname, allowed_emails and access_team_domain from a terraform.tfvars text. */
export function parseTfvars(text) {
  const string = (name) => new RegExp(`^${name}\\s*=\\s*"([^"]+)"`, "m").exec(text)?.[1];
  const list = /^allowed_emails\s*=\s*\[([^\]]*)\]/m.exec(text)?.[1] ?? "";
  return {
    hostname: string("app_hostname"),
    teamDomain: string("access_team_domain"),
    emails: [...list.matchAll(/"([^"]+)"/g)].map((match) => match[1].toLowerCase()),
  };
}

export async function verify({ env, environment, expected, fetch = globalThis.fetch }) {
  if (!["dev", "test", "prod"].includes(environment)) throw new Error("Unknown environment.");
  const token = env.CLOUDFLARE_API_TOKEN;
  const account = env.CLOUDFLARE_ACCOUNT_ID;
  if (!token || !/^[0-9a-f]{32}$/.test(account ?? "")) {
    throw new Error("Run through scripts/infra/terraform.sh (token and account ID missing).");
  }
  const base = `dls-${environment}`;
  const checks = [];
  const expect = (ok, message, detail = "") =>
    checks.push({
      state: ok ? "PASS" : "FAIL",
      message: ok || !detail ? message : `${message}: ${detail}`,
    });
  const get = async (path) => {
    const response = await fetch(`${API}/accounts/${account}${path}`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok || body.success === false) {
      throw new Error(
        `GET ${path.replace(/\/[0-9a-f-]{32,36}/g, "/…")} failed: HTTP ${response.status}`,
      );
    }
    return body.result;
  };

  // D1
  const databases = (await get(`/d1/database?name=${base}`)) ?? [];
  const database = databases.find((item) => item.name === base);
  expect(database !== undefined, `D1 database ${base} exists`);
  if (database) {
    const detail = await get(`/d1/database/${database.uuid}`);
    expect(
      detail.read_replication?.mode === "disabled",
      "D1 read replication is disabled",
      `mode ${detail.read_replication?.mode}`,
    );
  }

  // R2
  const bucketName = `${base}-media`;
  const bucket = await get(`/r2/buckets/${bucketName}`);
  expect(bucket?.name === bucketName, `R2 bucket ${bucketName} exists`);
  expect(
    (bucket?.storage_class ?? "Standard") === "Standard",
    "R2 storage class is Standard",
    bucket?.storage_class,
  );
  const managed = await get(`/r2/buckets/${bucketName}/domains/managed`);
  expect(managed?.enabled === false, "R2 public r2.dev URL is disabled", "it is enabled");
  const custom = await get(`/r2/buckets/${bucketName}/domains/custom`);
  const customCount = custom?.domains?.length ?? 0;
  expect(customCount === 0, "R2 bucket has no custom (public) domain", `${customCount} found`);

  // Access application and policies
  const apps = (await get("/access/apps")) ?? [];
  const app = apps.find((item) => item.name === `${base}-app`);
  expect(app !== undefined, `Access application ${base}-app exists`);
  const tokens = (await get("/access/service_tokens")) ?? [];
  const tokenIds = {};
  for (const role of ["uploader", "monitor"]) {
    const found = tokens.find((item) => item.name === `${base}-${role}`);
    tokenIds[role] = found?.id;
    expect(
      found !== undefined && Boolean(found.expires_at),
      `service token ${base}-${role} exists and expires (${found?.expires_at?.slice(0, 10) ?? "?"})`,
    );
  }
  if (app) {
    expect(app.domain === expected.hostname, `Access protects ${expected.hostname}`, app.domain);
    expect(app.type === "self_hosted", "Access application is self-hosted", app.type);
    expect(app.http_only_cookie_attribute === true, "Access cookie is HttpOnly");
    expect(app.service_auth_401_redirect === true, "rejected service requests get 401");
    expect(app.app_launcher_visible === false, "hidden from the App Launcher");
    const policies = [...(app.policies ?? [])].sort((a, b) => a.precedence - b.precedence);
    const names = policies.map((policy) => policy.name);
    const wanted = ["owner", "uploader", "monitor"].map((role) => `${base}-${role}`);
    expect(
      JSON.stringify(names) === JSON.stringify(wanted),
      `exactly three policies in order: ${wanted.join(", ")}`,
      names.join(", "),
    );
    for (const summary of policies) {
      const policy = await get(`/access/policies/${summary.id}`);
      const include = policy.include ?? [];
      const clean = (policy.exclude ?? []).length === 0 && (policy.require ?? []).length === 0;
      if (policy.name === `${base}-owner`) {
        const emails = include.map((rule) => rule.email?.email?.toLowerCase());
        const onlyEmails =
          policy.decision === "allow" &&
          emails.every(Boolean) &&
          JSON.stringify([...emails].sort()) === JSON.stringify([...expected.emails].sort());
        expect(
          onlyEmails,
          `owner policy allows only ${expected.emails.join(", ")}`,
          `decision ${policy.decision}, ${include.length} rule(s)`,
        );
      } else {
        const role = policy.name.slice(base.length + 1);
        const only =
          policy.decision === "non_identity" &&
          include.length === 1 &&
          include[0].service_token?.token_id === tokenIds[role];
        expect(only && clean, `${role} policy admits only the ${base}-${role} service token`);
      }
    }
  }

  // Unauthenticated probes: Access must answer before any Worker. Before the first deployment
  // workers.dev answers 404 (error 1042, or an HTML "There is nothing here yet" page: no Worker on this hostname) and Access cannot be
  // observed yet; that is reported as WAIT, not as a failure.
  const url = `https://${expected.hostname}/health`;
  const probe = async (headers = {}) => {
    const response = await fetch(url, {
      redirect: "manual",
      headers: { "User-Agent": USER_AGENT, ...headers },
    });
    const body = response.status === 404 ? await response.text() : "";
    return { response, notDeployed: /error code: 1042|There is nothing here yet/.test(body) };
  };
  const anonymous = await probe();
  const wrongToken = await probe({
    "CF-Access-Client-Id": "invalid.access",
    "CF-Access-Client-Secret": "invalid",
  });
  if (anonymous.notDeployed && wrongToken.notDeployed) {
    checks.push({
      state: "WAIT",
      message: `no Worker on ${expected.hostname} yet (error 1042); rerun after the first deployment to observe Access`,
    });
    return checks;
  }
  const location = anonymous.response.headers.get("location") ?? "";
  expect(
    anonymous.response.status === 302 &&
      location.includes(`${expected.teamDomain}/cdn-cgi/access/login`),
    "an anonymous request is redirected to the Access login",
    `HTTP ${anonymous.response.status}`,
  );
  expect(
    [401, 403].includes(wrongToken.response.status),
    "an invalid service token is refused",
    `HTTP ${wrongToken.response.status}`,
  );
  return checks;
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? "").href) {
  const environment = process.argv[2];
  try {
    const text = readFileSync(
      join(ROOT, "infrastructure/terraform/environments", environment ?? "", "terraform.tfvars"),
      "utf8",
    );
    const checks = await verify({ env: process.env, environment, expected: parseTfvars(text) });
    for (const { state, message } of checks) console.log(`${state.padEnd(5)} ${message}`);
    process.exit(checks.some((check) => check.state === "FAIL") ? 1 : 0);
  } catch (error) {
    console.error(`Verification failed: ${error.message}`);
    process.exit(1);
  }
}
