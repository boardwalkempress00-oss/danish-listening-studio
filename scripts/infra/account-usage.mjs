// Read-only account-wide usage report against the free-tier limits, for the monthly cost check.
// Run through the wrapper so the dls-terraform token stays in an environment variable:
//
//   scripts/infra/terraform.sh usage
//
// Queries the GraphQL Analytics API for the current calendar month (UTC): R2 storage per bucket
// (latest daily value), R2 Class A/B operations, Workers requests (busiest day) and D1 rows
// (busiest day). Other projects' buckets are summed, never named. Prints numbers only.
import { pathToFileURL } from "node:url";

const GRAPHQL = "https://api.cloudflare.com/client/v4/graphql";
const GB = 1e9;

/** Free-tier allowances (Workers Free, R2 Standard free tier, D1 Free). */
export const FREE = {
  r2StorageBytes: 10 * GB,
  r2ClassA: 1_000_000,
  r2ClassB: 10_000_000,
  workersRequestsPerDay: 100_000,
  d1RowsReadPerDay: 5_000_000,
  d1RowsWrittenPerDay: 100_000,
};

// Operation classes per R2 pricing; deletes and aborts are free, everything else is Class A.
const CLASS_B = new Set([
  "HeadBucket",
  "HeadObject",
  "GetObject",
  "UsageSummary",
  "GetBucketEncryption",
  "GetBucketLocation",
  "GetBucketCors",
  "GetBucketLifecycleConfiguration",
]);
const FREE_OPERATIONS = new Set(["DeleteObject", "DeleteBucket", "AbortMultipartUpload"]);

const QUERY = `query Usage($account: String!, $start: Date!, $end: Date!, $from: Time!, $to: Time!) {
  viewer { accounts(filter: { accountTag: $account }) {
    storage: r2StorageAdaptiveGroups(limit: 1000, filter: { date_geq: $start, date_leq: $end }, orderBy: [date_DESC]) {
      max { payloadSize metadataSize objectCount } dimensions { bucketName date }
    }
    operations: r2OperationsAdaptiveGroups(limit: 1000, filter: { datetime_geq: $from, datetime_leq: $to }) {
      sum { requests } dimensions { actionType }
    }
    workers: workersInvocationsAdaptive(limit: 1000, filter: { datetime_geq: $from, datetime_leq: $to }) {
      sum { requests } dimensions { date }
    }
    d1: d1AnalyticsAdaptiveGroups(limit: 1000, filter: { date_geq: $start, date_leq: $end }) {
      sum { rowsRead rowsWritten } dimensions { date }
    }
  } }
}`;

const sumByDate = (rows, field) => {
  const days = new Map();
  for (const row of rows) {
    const date = row.dimensions.date;
    days.set(date, (days.get(date) ?? 0) + (row.sum[field] ?? 0));
  }
  return Math.max(0, ...days.values());
};

/** Turns the GraphQL result into usage figures; `appPrefix` marks this app's buckets. */
export function summarise(account, appPrefix = "dls-") {
  const latest = new Map();
  for (const row of account.storage ?? []) {
    if (!latest.has(row.dimensions.bucketName)) latest.set(row.dimensions.bucketName, row.max);
  }
  const app = {};
  let otherBytes = 0;
  let otherBuckets = 0;
  for (const [name, max] of latest) {
    const bytes = (max.payloadSize ?? 0) + (max.metadataSize ?? 0);
    if (name.startsWith(appPrefix)) app[name] = bytes;
    else {
      otherBytes += bytes;
      otherBuckets += 1;
    }
  }
  let classA = 0;
  let classB = 0;
  for (const row of account.operations ?? []) {
    const action = row.dimensions.actionType;
    if (FREE_OPERATIONS.has(action)) continue;
    if (CLASS_B.has(action)) classB += row.sum.requests;
    else classA += row.sum.requests;
  }
  const appBytes = Object.values(app).reduce((total, bytes) => total + bytes, 0);
  return {
    app,
    otherBuckets,
    otherBytes,
    totalBytes: appBytes + otherBytes,
    classA,
    classB,
    workersPeakDay: sumByDate(account.workers ?? [], "requests"),
    d1ReadPeakDay: sumByDate(account.d1 ?? [], "rowsRead"),
    d1WrittenPeakDay: sumByDate(account.d1 ?? [], "rowsWritten"),
  };
}

const percent = (value, limit) => `${((100 * value) / limit).toFixed(1)}%`;
const gb = (bytes) => `${(bytes / GB).toFixed(2)} GB`;

/** Report lines; WARN at 80% of a free allowance. */
export function report(usage) {
  const lines = [];
  const line = (value, limit, text) =>
    lines.push(
      `${value >= 0.8 * limit ? "WARN" : "OK  "}  ${text} (${percent(value, limit)} of free)`,
    );
  for (const [name, bytes] of Object.entries(usage.app).sort()) {
    lines.push(`INFO  R2 ${name}: ${(bytes / 2 ** 20).toFixed(1)} MiB`);
  }
  lines.push(`INFO  R2 other buckets (${usage.otherBuckets}): ${gb(usage.otherBytes)}`);
  line(usage.totalBytes, FREE.r2StorageBytes, `R2 storage, whole account: ${gb(usage.totalBytes)}`);
  line(usage.classA, FREE.r2ClassA, `R2 Class A operations this month: ${usage.classA}`);
  line(usage.classB, FREE.r2ClassB, `R2 Class B operations this month: ${usage.classB}`);
  line(
    usage.workersPeakDay,
    FREE.workersRequestsPerDay,
    `Workers requests, busiest day: ${usage.workersPeakDay}`,
  );
  line(
    usage.d1ReadPeakDay,
    FREE.d1RowsReadPerDay,
    `D1 rows read, busiest day: ${usage.d1ReadPeakDay}`,
  );
  line(
    usage.d1WrittenPeakDay,
    FREE.d1RowsWrittenPerDay,
    `D1 rows written, busiest day: ${usage.d1WrittenPeakDay}`,
  );
  return lines;
}

export async function accountUsage({ env, now = new Date(), fetch = globalThis.fetch }) {
  const token = env.CLOUDFLARE_API_TOKEN;
  const account = env.CLOUDFLARE_ACCOUNT_ID;
  if (!token || !/^[0-9a-f]{32}$/.test(account ?? "")) {
    throw new Error("Run through scripts/infra/terraform.sh (token and account ID missing).");
  }
  const start = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), 1));
  const variables = {
    account,
    start: start.toISOString().slice(0, 10),
    end: now.toISOString().slice(0, 10),
    from: start.toISOString(),
    to: now.toISOString(),
  };
  const response = await fetch(GRAPHQL, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
    body: JSON.stringify({ query: QUERY, variables }),
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok || body.errors?.length) {
    const reason = body.errors?.[0]?.message ?? `HTTP ${response.status}`;
    throw new Error(`GraphQL analytics query failed: ${reason}`);
  }
  const result = body.data?.viewer?.accounts?.[0];
  if (!result)
    throw new Error(
      "No analytics for this account (does the token have Account Analytics: Read?).",
    );
  return summarise(result);
}

/**
 * Enabled notification policies that watch usage or billing (Notifications API), by alert type.
 * Returns null when the token may not read notifications.
 */
export async function billingAlerts({ env, fetch = globalThis.fetch }) {
  const response = await fetch(
    `https://api.cloudflare.com/client/v4/accounts/${env.CLOUDFLARE_ACCOUNT_ID}/alerting/v3/policies`,
    { headers: { Authorization: `Bearer ${env.CLOUDFLARE_API_TOKEN}` } },
  );
  const body = await response.json().catch(() => ({}));
  if (!response.ok || body.success === false) return null;
  return (body.result ?? [])
    .filter((policy) => policy.enabled && /billing|usage/i.test(policy.alert_type ?? ""))
    .map((policy) => policy.alert_type);
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? "").href) {
  try {
    const usage = await accountUsage({ env: process.env });
    console.log(`Usage since the 1st of this month (UTC), whole Cloudflare account:`);
    for (const text of report(usage)) console.log(text);
    const alerts = await billingAlerts({ env: process.env });
    console.log(
      alerts === null
        ? "INFO  billing notifications: not readable with this token (check Notifications in the dashboard)"
        : `${alerts.length > 0 ? "OK  " : "WARN"}  billing/usage notifications enabled: ${alerts.length}${alerts.length > 0 ? ` (${[...new Set(alerts)].join(", ")})` : ""}`,
    );
  } catch (error) {
    console.error(`Usage report failed: ${error.message}`);
    process.exit(1);
  }
}
