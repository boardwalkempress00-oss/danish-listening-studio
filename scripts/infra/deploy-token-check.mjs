// Read-only check of the dls-deploy API token (DLS_DEPLOY_API_TOKEN). Run through the wrapper:
//
//   scripts/infra/terraform.sh verify-deploy-token
//
// The token arrives in the environment variable DLS_DEPLOY_TOKEN_CHECK, never as an argument, and
// is never printed. Checks that it is active, that it can do what a deployment needs (read the
// account, list Workers and D1 databases), and that it is refused for what it must not do
// (R2 buckets, Access applications, service tokens): least privilege.
import { pathToFileURL } from "node:url";

const API = "https://api.cloudflare.com/client/v4";

export async function checkDeployToken({ env, fetch = globalThis.fetch }) {
  const token = env.DLS_DEPLOY_TOKEN_CHECK;
  const account = env.CLOUDFLARE_ACCOUNT_ID;
  if (!token) throw new Error("DLS_DEPLOY_API_TOKEN is not set in the credential file.");
  if (!/^[0-9a-f]{32}$/.test(account ?? "")) throw new Error("CLOUDFLARE_ACCOUNT_ID is not set.");
  const call = async (path) => {
    const response = await fetch(`${API}${path}`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    const body = await response.json().catch(() => ({}));
    return {
      ok: response.ok && body.success !== false,
      status: response.status,
      result: body.result,
    };
  };
  const checks = [];
  const add = (ok, message, failState = "FAIL") =>
    checks.push({ state: ok ? "PASS" : failState, message });

  let verify = await call("/user/tokens/verify");
  if (!verify.ok) verify = await call(`/accounts/${account}/tokens/verify`);
  add(verify.ok && verify.result?.status === "active", "dls-deploy token is active");
  if (checks[0].state !== "PASS") return checks;

  const needed = [
    [`/accounts/${account}`, "Account Settings: Read"],
    [`/accounts/${account}/workers/scripts`, "Workers Scripts: Edit"],
    [`/accounts/${account}/d1/database?per_page=1`, "D1: Edit"],
  ];
  for (const [path, permission] of needed) {
    const answer = await call(path);
    add(
      answer.ok,
      answer.ok ? `has ${permission}` : `missing ${permission} (HTTP ${answer.status})`,
    );
  }
  const forbidden = [
    [`/accounts/${account}/r2/buckets?per_page=1`, "R2 buckets"],
    [`/accounts/${account}/access/apps`, "Access applications"],
    [`/accounts/${account}/access/service_tokens`, "Access service tokens"],
  ];
  for (const [path, what] of forbidden) {
    const answer = await call(path);
    add(
      !answer.ok,
      answer.ok ? `can read ${what}: more than a deployment needs` : `refused for ${what}`,
      "WARN",
    );
  }
  return checks;
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? "").href) {
  try {
    const checks = await checkDeployToken({ env: process.env });
    for (const { state, message } of checks) console.log(`${state.padEnd(5)} ${message}`);
    process.exit(checks.some((check) => check.state === "FAIL") ? 1 : 0);
  } catch (error) {
    console.error(`Deploy token check failed: ${error.message}`);
    process.exit(1);
  }
}
