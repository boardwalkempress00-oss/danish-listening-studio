import assert from "node:assert/strict";
import { test } from "node:test";
import { status, tfvars } from "./cloudflare-status.mjs";
import { check, signedGet } from "./r2-check.mjs";

const ACCOUNT = "0123456789abcdef0123456789abcdef";
const env = { CLOUDFLARE_API_TOKEN: "t", CLOUDFLARE_ACCOUNT_ID: ACCOUNT };

function api(routes) {
  return async (url) => {
    const path = new URL(url).pathname.replace("/client/v4", "").replace(ACCOUNT, "{a}");
    const [statusCode, result] = routes[path] ?? [404, null];
    return Response.json(
      { success: statusCode < 400, result, errors: statusCode < 400 ? [] : [{ code: 1 }] },
      { status: statusCode },
    );
  };
}

const ready = {
  "/user/tokens/verify": [200, { status: "active" }],
  "/accounts/{a}/access/organizations": [200, { auth_domain: "lytte.cloudflareaccess.com" }],
  "/accounts/{a}/access/identity_providers": [200, [{ type: "onetimepin" }]],
  "/accounts/{a}/workers/subdomain": [200, { subdomain: "learner" }],
  "/accounts/{a}/r2/buckets": [
    200,
    { buckets: [{ name: "automation-assets" }, { name: "dls-terraform-state" }] },
  ],
  "/accounts/{a}/d1/database": [200, []],
};

test("reports a ready account without listing unrelated resources", async () => {
  const report = await status({ env, fetch: api(ready) });
  assert.equal(report.teamDomain, "lytte.cloudflareaccess.com");
  assert.equal(report.subdomain, "learner");
  assert.equal(report.otp, true);
  assert.ok(
    report.checks.every((c) => c.state === "PASS"),
    JSON.stringify(report.checks),
  );
  assert.equal(JSON.stringify(report).includes("automation-assets"), false);
});

test("names the missing setup or permission", async () => {
  const report = await status({
    env,
    fetch: api({
      ...ready,
      "/accounts/{a}/access/identity_providers": [200, [{ type: "github" }]],
      "/accounts/{a}/workers/subdomain": [403, null],
      "/accounts/{a}/r2/buckets": [200, { buckets: [{ name: "dls-dev-media" }] }],
    }),
  });
  const text = report.checks.map((c) => `${c.state} ${c.message}`).join("\n");
  assert.match(text, /TODO One-time PIN is not enabled/);
  assert.match(text, /TODO workers.dev subdomain: HTTP 403.*Workers Scripts: Read/);
  assert.match(text, /WARN R2: .*dls-dev-media/);
});

test("stops on an inactive token and accepts account-owned tokens", async () => {
  const bad = await status({ env, fetch: api({}) });
  assert.equal(bad.checks[0].state, "FAIL");
  const accountOwned = await status({
    env,
    fetch: api({
      ...ready,
      "/user/tokens/verify": [401, null],
      "/accounts/{a}/tokens/verify": [200, { status: "active" }],
    }),
  });
  assert.equal(accountOwned.checks[0].state, "PASS");
});

test("writes workers.dev terraform variables", () => {
  const content = tfvars({
    environment: "dev",
    subdomain: "learner",
    teamDomain: "lytte.cloudflareaccess.com",
    email: "Owner@Example.com",
  });
  assert.match(content, /app_hostname {7}= "dls-api-dev\.learner\.workers\.dev"/);
  assert.match(content, /allowed_emails {5}= \["owner@example\.com"\]/);
  assert.throws(() =>
    tfvars({ environment: "dev", subdomain: null, teamDomain: "x", email: "a@b.c" }),
  );
  assert.throws(() =>
    tfvars({
      environment: "dev",
      subdomain: "s",
      teamDomain: "t.cloudflareaccess.com",
      email: "x",
    }),
  );
});

test("signs R2 requests (SigV4) and interprets access results", async () => {
  const request = signedGet({
    endpoint: `https://${ACCOUNT}.r2.cloudflarestorage.com`,
    path: "/dls-terraform-state",
    query: { "max-keys": 1, "list-type": 2 },
    accessKeyId: "AKID",
    secretAccessKey: "secret",
    now: new Date("2026-12-03T10:00:00Z"),
  });
  assert.equal(
    request.url,
    `https://${ACCOUNT}.r2.cloudflarestorage.com/dls-terraform-state?list-type=2&max-keys=1`,
  );
  assert.match(
    request.headers.authorization,
    /^AWS4-HMAC-SHA256 Credential=AKID\/20261203\/auto\/s3\/aws4_request, SignedHeaders=host;x-amz-content-sha256;x-amz-date, Signature=[0-9a-f]{64}$/,
  );
  assert.equal(request.headers["x-amz-date"], "20261203T100000Z");

  const fake = async (url) => {
    const path = new URL(url).pathname;
    if (path === "/dls-terraform-state")
      return new Response("<ListBucketResult><Key>dev/x</Key></ListBucketResult>");
    return new Response("<Error><Code>AccessDenied</Code></Error>", { status: 403 });
  };
  const logs = [];
  const results = await check({
    env: {
      AWS_ENDPOINT_URL_S3: `https://${ACCOUNT}.r2.cloudflarestorage.com`,
      AWS_ACCESS_KEY_ID: "AKID",
      AWS_SECRET_ACCESS_KEY: "secret",
    },
    otherBucket: "other",
    fetch: fake,
    log: (line) => logs.push(line),
  });
  assert.deepEqual(results, {
    stateBucket: true,
    listBucketsRefused: true,
    otherBucketRefused: true,
  });
  assert.equal(logs.join("\n").includes("secret"), false);
  assert.match(logs[0], /1 object/);
});
