// Read-only check of the Terraform state credentials against R2 (S3 API, SigV4).
// Run through the wrapper so the credentials stay in environment variables:
//
//   scripts/infra/terraform.sh verify-r2
//
// 1. Lists the state bucket (must succeed).
// 2. Lists all buckets (a token restricted to one bucket must be refused).
// 3. Lists another bucket that is known to exist (must be refused).
// Never writes, never prints credentials, object keys or bucket names other than the state bucket.
import { createHash, createHmac } from "node:crypto";
import { pathToFileURL } from "node:url";

export const STATE_BUCKET = "dls-terraform-state";
const EMPTY_SHA256 = createHash("sha256").update("").digest("hex");

const hmac = (key, value) => createHmac("sha256", key).update(value).digest();
const encode = (value) =>
  encodeURIComponent(value).replace(
    /[!'()*]/g,
    (c) => `%${c.charCodeAt(0).toString(16).toUpperCase()}`,
  );

/** Builds a SigV4-signed GET request (service s3, region auto, unsigned-empty payload). */
export function signedGet({
  endpoint,
  path,
  query = {},
  accessKeyId,
  secretAccessKey,
  now = new Date(),
}) {
  const url = new URL(endpoint);
  const amzDate = now.toISOString().replace(/[:-]|\.\d{3}/g, "");
  const dateStamp = amzDate.slice(0, 8);
  const canonicalQuery = Object.keys(query)
    .sort()
    .map((key) => `${encode(key)}=${encode(String(query[key]))}`)
    .join("&");
  const headers = { host: url.host, "x-amz-content-sha256": EMPTY_SHA256, "x-amz-date": amzDate };
  const signedHeaders = Object.keys(headers).sort().join(";");
  const canonicalHeaders = Object.keys(headers)
    .sort()
    .map((key) => `${key}:${headers[key]}\n`)
    .join("");
  const canonicalRequest = [
    "GET",
    path,
    canonicalQuery,
    canonicalHeaders,
    signedHeaders,
    EMPTY_SHA256,
  ].join("\n");
  const scope = `${dateStamp}/auto/s3/aws4_request`;
  const stringToSign = [
    "AWS4-HMAC-SHA256",
    amzDate,
    scope,
    createHash("sha256").update(canonicalRequest).digest("hex"),
  ].join("\n");
  let key = hmac(`AWS4${secretAccessKey}`, dateStamp);
  for (const part of ["auto", "s3", "aws4_request"]) key = hmac(key, part);
  const signature = createHmac("sha256", key).update(stringToSign).digest("hex");
  return {
    url: `${url.origin}${path}${canonicalQuery ? `?${canonicalQuery}` : ""}`,
    headers: {
      "x-amz-content-sha256": EMPTY_SHA256,
      "x-amz-date": amzDate,
      authorization: `AWS4-HMAC-SHA256 Credential=${accessKeyId}/${scope}, SignedHeaders=${signedHeaders}, Signature=${signature}`,
    },
  };
}

function errorCode(body) {
  return /<Code>([^<]+)<\/Code>/.exec(body)?.[1] ?? "unknown";
}

export async function check({ env, otherBucket, fetch = globalThis.fetch, log = console.log }) {
  const credentials = {
    endpoint: env.AWS_ENDPOINT_URL_S3,
    accessKeyId: env.AWS_ACCESS_KEY_ID,
    secretAccessKey: env.AWS_SECRET_ACCESS_KEY,
  };
  for (const [name, value] of Object.entries(credentials)) {
    if (!value) throw new Error(`${name} is not set (run through scripts/infra/terraform.sh).`);
  }
  const get = async (path, query) => {
    const request = signedGet({ ...credentials, path, query });
    const response = await fetch(request.url, { headers: request.headers });
    return { status: response.status, body: await response.text() };
  };
  const results = {};

  const state = await get(`/${STATE_BUCKET}`, { "list-type": 2, "max-keys": 1000 });
  results.stateBucket = state.status === 200;
  if (results.stateBucket) {
    const count = (state.body.match(/<Key>/g) ?? []).length;
    log(`PASS  authenticated; ${STATE_BUCKET} is readable (${count} object(s))`);
  } else {
    log(`FAIL  listing ${STATE_BUCKET}: HTTP ${state.status} ${errorCode(state.body)}`);
  }

  const all = await get("/", {});
  results.listBucketsRefused = all.status === 403;
  log(
    results.listBucketsRefused
      ? "PASS  listing all buckets is refused (token is not account-wide for reading buckets)"
      : `WARN  listing all buckets returned HTTP ${all.status}; the token may cover more than the state bucket`,
  );

  if (otherBucket) {
    const other = await get(`/${otherBucket}`, { "list-type": 2, "max-keys": 1 });
    results.otherBucketRefused = other.status === 403;
    log(
      results.otherBucketRefused
        ? "PASS  another existing bucket is not readable with this token"
        : `WARN  another bucket answered HTTP ${other.status} ${errorCode(other.body)}; check the token's bucket restriction`,
    );
  }
  return results;
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? "").href) {
  const index = process.argv.indexOf("--other-bucket");
  const otherBucket = index === -1 ? undefined : process.argv[index + 1];
  try {
    const results = await check({ env: process.env, otherBucket });
    process.exit(results.stateBucket ? 0 : 1);
  } catch (error) {
    console.error(`R2 check failed: ${error.message}`);
    process.exit(1);
  }
}
