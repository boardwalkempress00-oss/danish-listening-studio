import assert from "node:assert/strict";
import { test } from "node:test";
import { accountUsage, billingAlerts, report, summarise } from "./account-usage.mjs";

const ACCOUNT = "0123456789abcdef0123456789abcdef";
const storage = (bucketName, date, payloadSize) => ({
  max: { payloadSize, metadataSize: 0, objectCount: 1 },
  dimensions: { bucketName, date },
});
const analytics = {
  storage: [
    storage("dls-dev-media", "2026-12-04", 3 * 2 ** 20),
    storage("dls-dev-media", "2026-12-03", 1 * 2 ** 20),
    storage("private-archive", "2026-12-04", 8.5e9),
  ],
  operations: [
    { sum: { requests: 900_000 }, dimensions: { actionType: "PutObject" } },
    { sum: { requests: 10 }, dimensions: { actionType: "GetObject" } },
    { sum: { requests: 99 }, dimensions: { actionType: "DeleteObject" } },
  ],
  workers: [
    { sum: { requests: 40 }, dimensions: { date: "2026-12-03" } },
    { sum: { requests: 30 }, dimensions: { date: "2026-12-03" } },
    { sum: { requests: 50 }, dimensions: { date: "2026-12-04" } },
  ],
  d1: [{ sum: { rowsRead: 10, rowsWritten: 2 }, dimensions: { date: "2026-12-04" } }],
};

test("uses the latest storage per bucket, sums other buckets and classifies operations", () => {
  const usage = summarise(analytics);
  assert.deepEqual(usage.app, { "dls-dev-media": 3 * 2 ** 20 });
  assert.equal(usage.otherBuckets, 1);
  assert.equal(usage.classA, 900_000);
  assert.equal(usage.classB, 10);
  assert.equal(usage.workersPeakDay, 70);
  const lines = report(usage).join("\n");
  assert.match(lines, /dls-dev-media: 3\.0 MiB/);
  assert.match(lines, /WARN {2}R2 storage, whole account: 8\.50 GB \(85\.0% of free\)/);
  assert.match(lines, /WARN {2}R2 Class A operations this month: 900000/);
  assert.equal(lines.includes("private-archive"), false);
});

test("queries the current month with the token in a header only", async () => {
  let sent;
  const fetch = async (url, init) => {
    sent = { url, init };
    return Response.json({ data: { viewer: { accounts: [analytics] } } });
  };
  const now = new Date("2026-12-04T10:00:00Z");
  const env = { CLOUDFLARE_API_TOKEN: "token-value", CLOUDFLARE_ACCOUNT_ID: ACCOUNT };
  await accountUsage({ env, now, fetch });
  const { variables } = JSON.parse(sent.init.body);
  assert.equal(variables.start, "2026-12-01");
  assert.equal(variables.end, "2026-12-04");
  assert.equal(sent.url.includes("token-value"), false);
  assert.equal(sent.init.headers.Authorization, "Bearer token-value");
  await assert.rejects(accountUsage({ env: {}, now, fetch }), /terraform\.sh/);
});

test("lists enabled billing and usage notifications, or null when not readable", async () => {
  const env = { CLOUDFLARE_API_TOKEN: "t", CLOUDFLARE_ACCOUNT_ID: ACCOUNT };
  const policies = [
    { enabled: true, alert_type: "billing_usage_alert" },
    { enabled: false, alert_type: "billing_usage_alert" },
    { enabled: true, alert_type: "workers_alert" },
  ];
  const ok = async () => Response.json({ success: true, result: policies });
  assert.deepEqual(await billingAlerts({ env, fetch: ok }), ["billing_usage_alert"]);
  const denied = async () => Response.json({ success: false }, { status: 403 });
  assert.equal(await billingAlerts({ env, fetch: denied }), null);
});
