import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { parseJsonc } from "../lib/jsonc.mjs";
import { settingsFrom } from "./configure-github.mjs";
import { monitor } from "./monitor.mjs";
import { renderConfig } from "./render-wrangler.mjs";
import { seedDeployed } from "./seed-synthetic.mjs";
import { checkOnce, parseArgs, SmokeError, smoke } from "./smoke.mjs";

const template = parseJsonc(
  readFileSync(new URL("../../apps/api/wrangler.jsonc", import.meta.url), "utf8"),
);
const HEX = "0123456789abcdef";
const inputs = (overrides = {}) => ({
  CLOUDFLARE_ACCOUNT_ID: HEX.repeat(2),
  DLS_APP_HOSTNAME: "dls-dev.example.com",
  DLS_D1_DATABASE_ID: "6b0f4a1e-2c3d-4e5f-8a9b-0c1d2e3f4a5b",
  DLS_ACCESS_TEAM_DOMAIN: "team.cloudflareaccess.com",
  DLS_ACCESS_AUD: HEX.repeat(4),
  DLS_UPLOADER_CLIENT_IDS: `${HEX.repeat(2)}.access`,
  DLS_MONITOR_CLIENT_IDS: `${"f".repeat(32)}.access`,
  DLS_ALLOWED_EMAILS: "owner@example.com",
  DLS_APP_VERSION: "0.1.0+abc1234",
  ...overrides,
});

test("renders a custom-domain configuration with every placeholder replaced", () => {
  const config = renderConfig(template, "dev", inputs());
  assert.equal(config.name, "dls-api-dev");
  assert.equal(config.env, undefined);
  assert.equal(config.workers_dev, false);
  assert.equal(config.preview_urls, false);
  assert.deepEqual(config.routes, [{ pattern: "dls-dev.example.com", custom_domain: true }]);
  assert.equal(config.d1_databases[0].database_id, inputs().DLS_D1_DATABASE_ID);
  assert.equal(config.d1_databases[0].database_name, "dls-dev");
  assert.equal(config.r2_buckets[0].bucket_name, "dls-dev-media");
  assert.equal(config.vars.ENVIRONMENT, "dev");
  assert.equal(config.vars.APP_VERSION, "0.1.0+abc1234");
  assert.equal(config.vars.MONITOR_CLIENT_IDS, `${"f".repeat(32)}.access`);
  assert.equal(config.assets.directory, "../web/dist");
  assert.equal(JSON.stringify(config).includes("REPLACE"), false);
});

test("renders a workers.dev configuration without routes", () => {
  const config = renderConfig(
    template,
    "test",
    inputs({ DLS_APP_HOSTNAME: "dls-api-test.learner.workers.dev" }),
  );
  assert.equal(config.workers_dev, true);
  assert.equal(config.routes, undefined);
  assert.equal(config.preview_urls, false);
});

test("prod keeps its own resources and quota", () => {
  const config = renderConfig(template, "prod", inputs({ DLS_APP_HOSTNAME: "lytte.example.com" }));
  assert.equal(config.r2_buckets[0].bucket_name, "dls-prod-media");
  assert.equal(config.vars.MAX_STORAGE_BYTES, String(2 * 2 ** 30));
});

test("the storage quotas stay within the agreed budget (ADR 0010)", () => {
  const quota = (name) => Number(template.env[name].vars.MAX_STORAGE_BYTES);
  assert.equal(quota("dev"), 250 * 2 ** 20);
  assert.equal(quota("test"), 250 * 2 ** 20);
  assert.equal(quota("prod"), 2 * 2 ** 30);
  // With ~6.5 GB already used by other buckets, the app may add at most ~2.7 GB to stay under
  // the 10 GB-month R2 free tier with headroom.
  const total = quota("dev") + quota("test") + quota("prod");
  assert.ok(total <= 2.7e9, `${total} bytes`);
});

test("translation stays within the free Workers AI allowance (ADR 0012)", () => {
  for (const name of ["dev", "test", "prod"]) {
    const config = renderConfig(
      template,
      name,
      inputs({ DLS_APP_HOSTNAME: `dls-${name}.example.com` }),
    );
    assert.deepEqual(config.ai, { binding: "AI" });
  }
  assert.equal(template.ai, undefined, "no Workers AI binding in local development and tests");
  const limit = (name) => Number(template.env[name].vars.MAX_TRANSLATION_CHARACTERS_PER_DAY);
  // m2m100-1.2b: 31,050 Neurons per million tokens, in and out. Danish averages well over 3
  // characters per token; English output is about as long as the input. All three environments
  // share the account's 10,000 free Neurons per day; keep the worst case under a third of it.
  const tokens = ((limit("dev") + limit("test") + limit("prod")) / 3) * 2;
  const neurons = (tokens * 31_050) / 1e6;
  assert.ok(neurons < 10_000 / 3, `${Math.round(neurons)} Neurons per day`);
});

test("refuses missing, placeholder or invalid inputs without echoing values", () => {
  assert.throws(
    () => renderConfig(template, "dev", inputs({ DLS_ACCESS_AUD: "", DLS_ALLOWED_EMAILS: "x" })),
    (error) =>
      /DLS_ACCESS_AUD is missing/.test(error.message) &&
      /DLS_ALLOWED_EMAILS is invalid/.test(error.message),
  );
  assert.throws(
    () => renderConfig(template, "dev", inputs({ DLS_D1_DATABASE_ID: "REPLACE-me" })),
    /DLS_D1_DATABASE_ID is missing/,
  );
  // A dev deployment must not take over a production-looking hostname.
  assert.throws(
    () => renderConfig(template, "dev", inputs({ DLS_APP_HOSTNAME: "lytte.example.com" })),
    /must contain "dev"/,
  );
  assert.throws(
    () => renderConfig(template, "dev", inputs({ DLS_APP_HOSTNAME: "dls-api-test.x.workers.dev" })),
    /dls-api-dev/,
  );
  assert.throws(() => renderConfig(template, "local", inputs()), /environment must be one of/);
  const secret = "secret-owner@example.com";
  assert.throws(
    () => renderConfig(template, "dev", inputs({ DLS_ALLOWED_EMAILS: `${secret},bad` })),
    (error) => !error.message.includes(secret),
  );
});

test("maps Terraform outputs to GitHub variables and secrets", () => {
  const out = (value) => ({ value });
  const settings = settingsFrom("dev", {
    account_id: out("a".repeat(32)),
    app_hostname: out("dls-dev.example.com"),
    d1_database_id: out("id"),
    access_team_domain: out("team.cloudflareaccess.com"),
    access_application_aud: out("aud"),
    uploader_service_token_client_id: out("up.access"),
    monitor_service_token_client_id: out("mon.access"),
    monitor_service_token_client_secret: out("s3cret"),
    allowed_emails: out(["a@example.com", "b@example.com"]),
  });
  assert.equal(settings.variables.DLS_APP_HOSTNAME, "dls-dev.example.com");
  assert.deepEqual(settings.secrets, {
    DLS_ALLOWED_EMAILS: "a@example.com,b@example.com",
    DLS_MONITOR_CLIENT_SECRET: "s3cret",
  });
  assert.equal(Object.values(settings.variables).includes("s3cret"), false);
  assert.equal(settings.monitor.variables.DLS_DEV_URL, "https://dls-dev.example.com");
  assert.equal(settings.monitor.secrets.DLS_DEV_MONITOR_CLIENT_SECRET, "s3cret");
  assert.throws(() => settingsFrom("dev", {}), /terraform output account_id is missing/);
});

/** A fake deployed environment behind Access. */
function fakeSite({ health = {}, anonymous = 302, version = "v1", usage = {}, meRole } = {}) {
  return async (url, init = {}) => {
    const path = new URL(url).pathname;
    if (!String(init.headers?.["User-Agent"] ?? "").startsWith("DanishListeningStudio")) {
      return new Response("error code: 1010", { status: 403 }); // workers.dev integrity check
    }
    const authed = init.headers?.["CF-Access-Client-Id"] === "id";
    if (!authed) {
      return new Response(null, {
        status: anonymous,
        headers: { location: "https://team.cloudflareaccess.com/cdn-cgi/access/login/x" },
      });
    }
    const json = (body, status = 200) => Response.json(body, { status });
    switch (path) {
      case "/api/v1/health":
        return json({
          status: "ok",
          environment: "dev",
          version,
          checks: { database: true, storage: true },
          ...health,
        });
      case "/api/v1/me":
        return json({ role: meRole ?? "monitor", email: null });
      case "/api/v1/usage":
        return json({ stored_bytes: 100, quota_bytes: 1000, lessons: 3, ...usage });
      case "/api/v1/lessons":
      case "/api/v1/vocabulary":
        return json({ error: { code: "forbidden" } }, 403);
      case "/":
        return new Response('<link rel="manifest" href="/manifest.webmanifest">');
      default:
        return new Response("ok");
    }
  };
}

const credentials = { clientId: "id", clientSecret: "secret" };
const base = { url: "https://dls-dev.example.com", environment: "dev", credentials };

test("smoke test passes against a healthy, Access-protected deployment", async () => {
  const health = await checkOnce({ ...base, version: "v1", fetch: fakeSite() });
  assert.equal(health.status, "ok");
});

test("smoke test fails on every unsafe or unhealthy condition", async () => {
  const cases = [
    [{ anonymous: 200 }, /must be blocked by Access/],
    [{ health: { status: "degraded", checks: { database: false } } }, /Health status/],
    [{ health: { environment: "prod" } }, /Environment is prod/],
    [{ version: "old" }, /Version is old/],
    [{ meRole: "owner" }, /recognized as owner/],
  ];
  for (const [site, message] of cases) {
    await assert.rejects(
      checkOnce({ ...base, version: "v1", fetch: fakeSite(site) }),
      (error) => error instanceof SmokeError && message.test(error.message),
    );
  }
  await assert.rejects(
    checkOnce({ ...base, url: "http://dls-dev.example.com", fetch: fakeSite() }),
    /HTTPS/,
  );
});

test("smoke test retries while a deployment propagates", async () => {
  let calls = 0;
  const site = fakeSite();
  const flaky = async (url, init) => {
    calls += 1;
    return calls <= 2 ? new Response("starting", { status: 200 }) : site(url, init);
  };
  const logs = [];
  await smoke({ ...base, fetch: flaky, attempts: 3, delayMs: 0, log: (line) => logs.push(line) });
  assert.ok(logs.some((line) => line.startsWith("Attempt 1/3")));
  assert.ok(logs.at(-1).startsWith("Smoke test passed"));
});

test("parses smoke arguments", () => {
  assert.deepEqual(parseArgs(["--url", "https://x", "--environment", "dev"]), {
    url: "https://x",
    environment: "dev",
  });
  assert.throws(() => parseArgs(["--url"]), /Usage/);
  assert.throws(() => parseArgs(["--url", "https://x"]), /required/);
});

test("monitoring alerts on unhealthy environments and storage near the quota", async () => {
  const quiet = () => undefined;
  const ok = await monitor({ ...base, fetch: fakeSite(), log: quiet });
  assert.equal(ok.fraction, 0.1);
  await assert.rejects(
    monitor({ ...base, fetch: fakeSite({ usage: { stored_bytes: 850 } }), log: quiet }),
    /storage at 85.0% of the quota/,
  );
  await assert.rejects(
    monitor({ ...base, fetch: fakeSite({ health: { status: "degraded" } }), log: quiet }),
    /unhealthy/,
  );
});

test("synthetic lessons are never seeded into prod or over plain HTTP", async () => {
  const fetchProd = async () => Response.json({ environment: "prod" });
  const original = globalThis.fetch;
  globalThis.fetch = fetchProd;
  try {
    await assert.rejects(
      seedDeployed({ url: "https://lytte.example.com", auth: {}, lessons: [], log: () => {} }),
      /dev or test only/,
    );
  } finally {
    globalThis.fetch = original;
  }
  await assert.rejects(
    seedDeployed({ url: "http://dls-dev.example.com", auth: {}, lessons: [] }),
    /HTTPS/,
  );
});

test("finds the Worker version to roll back to", async () => {
  const { currentVersion } = await import("./current-version.mjs");
  const a = "11111111-1111-4111-8111-111111111111";
  const b = "22222222-2222-4222-8222-222222222222";
  const deployments = [
    { created_on: "2026-12-01T10:00:00Z", versions: [{ version_id: a, percentage: 100 }] },
    { created_on: "2026-12-02T10:00:00Z", versions: [{ version_id: b, percentage: 100 }] },
  ];
  assert.equal(currentVersion(JSON.stringify(deployments)), b);
  assert.equal(currentVersion("[]"), "");
  assert.equal(currentVersion("not json"), "");
  assert.equal(currentVersion(JSON.stringify([{ versions: [{ version_id: "x" }] }])), "");
});
