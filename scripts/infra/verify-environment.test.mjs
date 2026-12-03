import assert from "node:assert/strict";
import { test } from "node:test";
import { parseTfvars, verify } from "./verify-environment.mjs";

const ACCOUNT = "0123456789abcdef0123456789abcdef";
const env = { CLOUDFLARE_API_TOKEN: "t", CLOUDFLARE_ACCOUNT_ID: ACCOUNT };
const HOST = "dls-api-dev.learner.workers.dev";
const TEAM = "lytte.cloudflareaccess.com";
const expected = { hostname: HOST, teamDomain: TEAM, emails: ["owner@example.com"] };

const policy = (id, name, decision, include) => ({ id, name, decision, include, exclude: [] });
const healthy = () => ({
  "/d1/database": [{ name: "dls-dev", uuid: "d1-uuid-0000000000000000000000000000" }],
  "/d1/database/d1-uuid-0000000000000000000000000000": { read_replication: { mode: "disabled" } },
  "/r2/buckets/dls-dev-media": { name: "dls-dev-media", storage_class: "Standard" },
  "/r2/buckets/dls-dev-media/domains/managed": { enabled: false },
  "/r2/buckets/dls-dev-media/domains/custom": { domains: [] },
  "/access/service_tokens": [
    { id: "tok-up", name: "dls-dev-uploader", expires_at: "2027-12-03T00:00:00Z" },
    { id: "tok-mon", name: "dls-dev-monitor", expires_at: "2027-12-03T00:00:00Z" },
    { id: "other", name: "someone-else", expires_at: "2027-01-01T00:00:00Z" },
  ],
  "/access/apps": [
    {
      name: "dls-dev-app",
      domain: HOST,
      type: "self_hosted",
      http_only_cookie_attribute: true,
      service_auth_401_redirect: true,
      app_launcher_visible: false,
      policies: [
        { id: "p-mon", name: "dls-dev-monitor", precedence: 3 },
        { id: "p-own", name: "dls-dev-owner", precedence: 1 },
        { id: "p-up", name: "dls-dev-uploader", precedence: 2 },
      ],
    },
  ],
  "/access/policies/p-own": policy("p-own", "dls-dev-owner", "allow", [
    { email: { email: "Owner@Example.com" } },
  ]),
  "/access/policies/p-up": policy("p-up", "dls-dev-uploader", "non_identity", [
    { service_token: { token_id: "tok-up" } },
  ]),
  "/access/policies/p-mon": policy("p-mon", "dls-dev-monitor", "non_identity", [
    { service_token: { token_id: "tok-mon" } },
  ]),
});

function fakeFetch(routes, site) {
  const seen = [];
  const fetch = async (url, init) => {
    const parsed = new URL(url);
    if (parsed.hostname === HOST) {
      seen.push(init.headers["User-Agent"]);
      return site(init.headers);
    }
    const path = parsed.pathname.replace(`/client/v4/accounts/${ACCOUNT}`, "");
    const result = routes[path];
    return Response.json(
      { success: result !== undefined, result: result ?? null },
      { status: result === undefined ? 404 : 200 },
    );
  };
  return { fetch, seen };
}

const accessSite = (headers) =>
  headers["CF-Access-Client-Id"]
    ? new Response("", { status: 401 })
    : new Response("", {
        status: 302,
        headers: { location: `https://${TEAM}/cdn-cgi/access/login/${HOST}?kid=x` },
      });

test("parses the environment's terraform.tfvars", () => {
  const parsed = parseTfvars(
    `# comment\napp_hostname = "${HOST}"\nallowed_emails = ["A@Example.com", "b@example.com"]\naccess_team_domain = "${TEAM}"\n`,
  );
  assert.deepEqual(parsed, {
    hostname: HOST,
    teamDomain: TEAM,
    emails: ["a@example.com", "b@example.com"],
  });
});

test("passes a correctly provisioned and protected environment", async () => {
  const { fetch, seen } = fakeFetch(healthy(), accessSite);
  const checks = await verify({ env, environment: "dev", expected, fetch });
  assert.ok(
    checks.every((check) => check.state === "PASS"),
    JSON.stringify(checks.filter((check) => check.state !== "PASS")),
  );
  assert.ok(seen.every((agent) => /^DanishListeningStudio-/.test(agent)));
  assert.equal(JSON.stringify(checks).includes("tok-"), false);
});

test("reports WAIT, not FAIL, while no Worker is deployed", async () => {
  const { fetch } = fakeFetch(healthy(), () => new Response("error code: 1042", { status: 404 }));
  const checks = await verify({ env, environment: "dev", expected, fetch });
  assert.equal(checks.at(-1).state, "WAIT");
  assert.equal(
    checks.some((check) => check.state === "FAIL"),
    false,
  );
});

test("fails a public bucket, an extra email, a foreign token and a reachable Worker", async () => {
  const routes = healthy();
  routes["/r2/buckets/dls-dev-media/domains/managed"] = { enabled: true };
  routes["/access/policies/p-own"].include.push({ email: { email: "stranger@example.com" } });
  routes["/access/policies/p-up"].include = [{ service_token: { token_id: "other" } }];
  const { fetch } = fakeFetch(routes, () => new Response("ok", { status: 200 }));
  const checks = await verify({ env, environment: "dev", expected, fetch });
  const failed = checks.filter((check) => check.state === "FAIL").map((check) => check.message);
  assert.equal(failed.length, 5, failed.join("\n"));
  assert.match(failed.join("\n"), /r2\.dev URL/);
  assert.match(failed.join("\n"), /owner policy/);
  assert.match(failed.join("\n"), /uploader policy/);
  assert.match(failed.join("\n"), /anonymous request.*HTTP 200/);
});

test("refuses to run without the wrapper's credentials", async () => {
  await assert.rejects(
    verify({ env: {}, environment: "dev", expected, fetch: fakeFetch({}, accessSite).fetch }),
    /terraform\.sh/,
  );
});
