import assert from "node:assert/strict";
import { test } from "node:test";
import { liveCheck } from "./live-check.mjs";

const HOST = "https://dls-api-dev.example.workers.dev";
const LESSON = "e5faa9f0ffb2884a3e17b4bd54207a78";
const uploader = { clientId: "up.access", clientSecret: "up-secret" };
const monitor = { clientId: "mon.access", clientSecret: "mon-secret" };

/** A fake deployment that behaves like Access + the Worker; `breaks` disables one rule. */
function site(breaks = "") {
  return async (url, init = {}) => {
    const { pathname, hostname } = new URL(url);
    const method = init.method ?? "GET";
    const h = init.headers ?? {};
    const json = (status, body, headers = {}) =>
      Response.json(body, { status, headers: { "cache-control": "no-store", ...headers } });
    if (hostname.endsWith("r2.cloudflarestorage.com")) return new Response("", { status: 400 });
    const role =
      h["CF-Access-Client-Id"] === uploader.clientId
        ? "uploader"
        : h["CF-Access-Client-Id"] === monitor.clientId
          ? "monitor"
          : null;
    if (role === null && !(breaks === "anonymous" && pathname === "/api/v1/lessons")) {
      return new Response("", {
        status: 302,
        headers: { location: "https://team/cdn-cgi/access/login" },
      });
    }
    if (!pathname.startsWith("/api/")) {
      if (pathname === "/manifest.webmanifest") {
        return Response.json({
          display: "standalone",
          start_url: "/",
          icons: [{ sizes: "512x512" }],
        });
      }
      if (pathname === "/sw.js") {
        return new Response("", {
          headers: { "content-type": "text/javascript", "cache-control": "no-cache" },
        });
      }
      if (pathname.startsWith("/icons/"))
        return new Response("", { headers: { "content-type": "image/png" } });
      return new Response('<link rel="manifest"><link rel="apple-touch-icon">', {
        headers: {
          "content-security-policy": "frame-ancestors 'none'",
          "x-content-type-options": "nosniff",
        },
      });
    }
    if (role === null) return json(200, []); // the "anonymous" leak
    const forbidden = () => json(403, { error: { code: "forbidden" } });
    if (method !== "GET" && !h["X-DLS-Client"]) return forbidden();
    if (pathname === "/api/v1/health") return json(200, { status: "ok", environment: "dev" });
    if (pathname === "/api/v1/me") return json(200, { role });
    if (pathname === "/api/v1/usage") return role === "monitor" ? json(200, {}) : forbidden();
    if (pathname === "/api/v1/translation/check" && role === "monitor") {
      if (breaks === "translation") {
        return json(503, { error: { code: "translation_unavailable" } });
      }
      return json(200, {
        model: "@cf/meta/m2m100-1.2b",
        danish: "Jeg drikker kaffe hver morgen.",
        english: "I drink coffee every morning.",
        duration_ms: 420,
      });
    }
    if (pathname.endsWith("/transcript/verified") && role === "uploader") {
      if (breaks === "verified") return json(200, { status: "ready" });
      return json(409, { error: { code: "conflict" } });
    }
    if (pathname === `/api/v1/lessons/${LESSON}` && method === "GET" && role === "uploader") {
      return json(200, { status: "ready" });
    }
    if (pathname.endsWith("ffffffff") && role === "uploader") {
      if (method === "PUT") return json(413, { error: { code: "payload_too_large" } });
      return json(404, { error: { code: "not_found" } });
    }
    if (breaks === "uploader-reads" && role === "uploader" && pathname === "/api/v1/vocabulary") {
      return json(200, []);
    }
    return forbidden();
  };
}

const run = (breaks) =>
  liveCheck({
    url: HOST,
    uploader,
    monitor,
    account: "a".repeat(32),
    lesson: LESSON,
    fetch: site(breaks),
  });

test("passes a correctly protected deployment", async () => {
  const results = await run();
  const failed = results.filter((r) => r.state === "FAIL");
  assert.deepEqual(failed, []);
  assert.ok(results.length >= 50);
  assert.equal(JSON.stringify(results).includes("secret"), false);
});

test("fails when anonymous requests or the uploader can read private data", async () => {
  const anonymous = (await run("anonymous")).filter((r) => r.state === "FAIL");
  assert.deepEqual(
    anonymous.map((r) => r.message),
    [
      "anonymous GET /api/v1/lessons blocked (HTTP 200)",
      "forged Access token and cookie blocked (HTTP 200)",
    ],
  );
  const uploaderReads = (await run("uploader-reads")).filter((r) => r.state === "FAIL");
  assert.equal(uploaderReads.length, 1);
  assert.match(uploaderReads[0].message, /uploader refused GET \/api\/v1\/vocabulary/);
});

test("fails when Danish→English translation does not work", async () => {
  const failed = (await run("translation")).filter((r) => r.state === "FAIL");
  assert.deepEqual(
    failed.map((r) => r.message),
    ["Danish→English translation works (HTTP 503, translation_unavailable)"],
  );
});

test("refuses plain HTTP", async () => {
  await assert.rejects(
    liveCheck({ url: "http://example.com", uploader, monitor, fetch: site() }),
    /HTTPS/,
  );
});

test("fails when the uploader can change a published lesson's transcript", async () => {
  const failed = (await run("verified")).filter((r) => r.state === "FAIL");
  assert.deepEqual(
    failed.map((r) => r.message),
    [`uploader cannot change the published lesson ${LESSON} (HTTP 200)`],
  );
});
