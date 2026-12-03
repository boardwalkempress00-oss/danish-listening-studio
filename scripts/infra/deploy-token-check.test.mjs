import assert from "node:assert/strict";
import { test } from "node:test";
import { checkDeployToken } from "./deploy-token-check.mjs";

const ACCOUNT = "0123456789abcdef0123456789abcdef";
const env = { DLS_DEPLOY_TOKEN_CHECK: "secret-value", CLOUDFLARE_ACCOUNT_ID: ACCOUNT };

function api(allowed) {
  return async (url) => {
    const path = new URL(url).pathname.replace("/client/v4", "").replace(ACCOUNT, "{a}");
    const ok = allowed.includes(path);
    return Response.json(
      { success: ok, result: path.endsWith("/verify") ? { status: "active" } : [] },
      { status: ok ? 200 : 403 },
    );
  };
}

const deployOnly = [
  "/user/tokens/verify",
  "/accounts/{a}",
  "/accounts/{a}/workers/scripts",
  "/accounts/{a}/d1/database",
];

test("passes a least-privilege deployment token without printing it", async () => {
  const checks = await checkDeployToken({ env, fetch: api(deployOnly) });
  assert.ok(
    checks.every((check) => check.state === "PASS"),
    JSON.stringify(checks),
  );
  assert.equal(JSON.stringify(checks).includes("secret-value"), false);
});

test("fails a missing permission and warns about extra ones", async () => {
  const checks = await checkDeployToken({
    env,
    fetch: api([...deployOnly.filter((p) => !p.includes("d1")), "/accounts/{a}/access/apps"]),
  });
  const text = checks.map((check) => `${check.state} ${check.message}`).join("\n");
  assert.match(text, /FAIL missing D1: Edit/);
  assert.match(text, /WARN can read Access applications/);
});

test("stops on an inactive token", async () => {
  const checks = await checkDeployToken({ env, fetch: api([]) });
  assert.deepEqual(
    checks.map((check) => check.state),
    ["FAIL"],
  );
});
