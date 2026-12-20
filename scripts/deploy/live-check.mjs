// Live security and functional check of a deployed environment, using both service tokens.
// Read-only apart from one rejected request (an oversized registration, refused before any write).
//
//   DLS_UPLOADER_CLIENT_ID=… DLS_UPLOADER_CLIENT_SECRET=… \
//   DLS_MONITOR_CLIENT_ID=… DLS_MONITOR_CLIENT_SECRET=… [CLOUDFLARE_ACCOUNT_ID=…] \
//     node scripts/deploy/live-check.mjs --url https://<host> [--lesson <id of a ready lesson>]
//
// Checks:
// - anonymous requests (and forged Access tokens or cookies) never reach the app or its data;
// - the monitor token reads only /health, /usage and /me;
// - the uploader token can register lessons but cannot read the library, media, progress,
//   vocabulary or usage, nor delete or edit lessons, nor change a published lesson's transcript;
// - oversized audio is refused (413) before anything is stored;
// - the R2 bucket is not reachable without credentials;
// - the web app shell, manifest, service worker, icons and security headers are served.
// The owner's flows need an interactive One-time PIN login and are covered by the iPhone checklist.
import { pathToFileURL } from "node:url";
import { USER_AGENT } from "../lib/http.mjs";

const BLOCKED = new Set([301, 302, 303, 307, 308, 401, 403]);
const PRIVATE_PATHS = [
  "/",
  "/index.html",
  "/manifest.webmanifest",
  "/sw.js",
  "/api/v1/health",
  "/api/v1/me",
  "/api/v1/usage",
  "/api/v1/lessons",
  "/api/v1/podcasts",
  "/api/v1/progress",
  "/api/v1/vocabulary",
  "/api/v1/translation/check",
];

export async function liveCheck({
  url,
  uploader,
  monitor,
  account,
  lesson,
  fetch = globalThis.fetch,
}) {
  const base = new URL(url);
  if (base.protocol !== "https:") throw new Error("A deployed environment is reached over HTTPS.");
  const results = [];
  const record = (ok, message) => results.push({ state: ok ? "PASS" : "FAIL", message });
  // Writes carry X-DLS-Client like every real client (the API's cross-site request guard), so
  // that the role checks, not the missing header, decide the outcome; one check omits it.
  const request = (path, { auth, method = "GET", headers = {}, body, clientHeader = true } = {}) =>
    fetch(new URL(path, base), {
      method,
      body,
      redirect: "manual",
      headers: {
        "User-Agent": USER_AGENT,
        ...(method !== "GET" && clientHeader ? { "X-DLS-Client": "live-check" } : {}),
        ...(auth
          ? { "CF-Access-Client-Id": auth.clientId, "CF-Access-Client-Secret": auth.clientSecret }
          : {}),
        ...headers,
      },
    });
  const code = async (response) => {
    try {
      return (await response.json())?.error?.code ?? null;
    } catch {
      return null;
    }
  };
  const lessonPath = lesson ? `/api/v1/lessons/${lesson}` : "/api/v1/lessons/0000000000000000";

  // 1. Anonymous and forged credentials.
  const anonymousPaths = [...PRIVATE_PATHS, `${lessonPath}/audio`, `${lessonPath}/transcript`];
  for (const path of anonymousPaths) {
    const response = await request(path);
    record(BLOCKED.has(response.status), `anonymous GET ${path} blocked (HTTP ${response.status})`);
  }
  // An unsigned ("alg": "none") token claiming an email, built here so it is obviously fake.
  const part = (value) => Buffer.from(JSON.stringify(value)).toString("base64url");
  const unsigned = `${part({ alg: "none" })}.${part({ email: "owner@example.com" })}.`;
  const forged = await request("/api/v1/lessons", {
    headers: { "Cf-Access-Jwt-Assertion": unsigned, Cookie: "CF_Authorization=forged" },
  });
  record(
    BLOCKED.has(forged.status),
    `forged Access token and cookie blocked (HTTP ${forged.status})`,
  );
  const anonymousWrite = await request(lessonPath, { method: "PUT", body: "{}" });
  record(
    BLOCKED.has(anonymousWrite.status),
    `anonymous PUT ${lessonPath} blocked (HTTP ${anonymousWrite.status})`,
  );
  const anonymousEdit = await request(`${lessonPath}/transcript/edit`, {
    method: "PUT",
    body: "{}",
  });
  record(
    BLOCKED.has(anonymousEdit.status),
    `anonymous transcript edit blocked (HTTP ${anonymousEdit.status})`,
  );

  // 2. Monitor token: health, usage and identity only.
  const health = await request("/api/v1/health", { auth: monitor });
  const healthBody = health.status === 200 ? await health.json() : {};
  record(
    health.status === 200 && healthBody.status === "ok",
    `monitor reads /health (HTTP ${health.status}, ${healthBody.environment ?? "?"})`,
  );
  const usage = await request("/api/v1/usage", { auth: monitor });
  record(usage.status === 200, `monitor reads /usage (HTTP ${usage.status})`);
  const me = await request("/api/v1/me", { auth: monitor });
  const meBody = me.status === 200 ? await me.json() : {};
  record(
    meBody.role === "monitor",
    `monitor is identified as monitor (${meBody.role ?? me.status})`,
  );
  for (const path of [
    "/api/v1/lessons",
    "/api/v1/podcasts",
    "/api/v1/progress",
    "/api/v1/vocabulary",
    lessonPath,
    `${lessonPath}/audio`,
    `${lessonPath}/transcript`,
  ]) {
    const response = await request(path, { auth: monitor });
    record(response.status === 403, `monitor refused GET ${path} (HTTP ${response.status})`);
  }
  // Real machine translation (Workers AI) of a fixed, invented Danish sentence: the same code
  // path that translates corrected sentences when the owner saves.
  const translation = await request("/api/v1/translation/check", { auth: monitor });
  const translated = translation.status === 200 ? await translation.json() : {};
  record(
    translation.status === 200 &&
      /coffee/i.test(translated.english ?? "") &&
      /morning/i.test(translated.english ?? ""),
    `Danish→English translation works (HTTP ${translation.status}${
      translation.status === 200
        ? `, ${translated.model}: "${translated.danish}" → "${translated.english}", ${translated.duration_ms} ms`
        : `, ${await code(translation)}`
    })`,
  );
  const monitorWrite = await request(lessonPath, {
    auth: monitor,
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: "{}",
  });
  record(
    monitorWrite.status === 403,
    `monitor refused PUT ${lessonPath} (HTTP ${monitorWrite.status})`,
  );
  for (const method of ["PUT", "DELETE"]) {
    const response = await request(`${lessonPath}/transcript/edit`, {
      auth: monitor,
      method,
      headers: { "Content-Type": "application/json", "If-Match": `"${"0".repeat(64)}"` },
      body: method === "PUT" ? "{}" : undefined,
    });
    record(
      response.status === 403,
      `monitor refused ${method} transcript edit (HTTP ${response.status})`,
    );
  }

  // 3. Uploader token: ingestion only.
  const uploaderMe = await request("/api/v1/me", { auth: uploader });
  const uploaderBody = uploaderMe.status === 200 ? await uploaderMe.json() : {};
  record(
    uploaderBody.role === "uploader",
    `uploader is identified as uploader (${uploaderBody.role ?? uploaderMe.status})`,
  );
  for (const path of [
    "/api/v1/usage",
    "/api/v1/lessons",
    "/api/v1/podcasts",
    "/api/v1/progress",
    "/api/v1/vocabulary",
    "/api/v1/translation/check",
    `${lessonPath}/audio`,
    `${lessonPath}/transcript`,
  ]) {
    const response = await request(path, { auth: uploader });
    record(response.status === 403, `uploader refused GET ${path} (HTTP ${response.status})`);
  }
  for (const method of ["PUT", "DELETE"]) {
    const response = await request(`${lessonPath}/transcript/edit`, {
      auth: uploader,
      method,
      headers: { "Content-Type": "application/json", "If-Match": `"${"0".repeat(64)}"` },
      body: method === "PUT" ? "{}" : undefined,
    });
    record(
      response.status === 403,
      `uploader refused ${method} transcript edit (HTTP ${response.status})`,
    );
  }
  for (const method of ["DELETE", "PATCH"]) {
    const response = await request(lessonPath, {
      auth: uploader,
      method,
      headers: { "Content-Type": "application/json" },
      body: method === "PATCH" ? "{}" : undefined,
    });
    record(
      response.status === 403,
      `uploader refused ${method} ${lessonPath} (HTTP ${response.status})`,
    );
  }
  // The verified transcript before publication (ADR 0013) never changes a published lesson.
  if (lesson) {
    const verified = await request(`${lessonPath}/transcript/verified`, {
      auth: uploader,
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    record(
      verified.status === 409 && (await code(verified)) === "conflict",
      `uploader cannot change the published lesson ${lesson} (HTTP ${verified.status})`,
    );
  }
  const monitorVerified = await request(`${lessonPath}/transcript/verified`, {
    auth: monitor,
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: "{}",
  });
  record(
    monitorVerified.status === 403,
    `monitor refused PUT verified transcript (HTTP ${monitorVerified.status})`,
  );
  if (lesson) {
    const own = await request(lessonPath, { auth: uploader });
    const ownBody = own.status === 200 ? await own.json() : {};
    record(
      own.status === 200 && ownBody.status === "ready",
      `uploader reads the status of lesson ${lesson} (${ownBody.status ?? own.status})`,
    );
  }

  const noHeader = await request(lessonPath, {
    auth: uploader,
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: "{}",
    clientHeader: false,
  });
  record(
    noHeader.status === 403 && (await code(noHeader)) === "forbidden",
    `a write without the X-DLS-Client header is refused (HTTP ${noHeader.status})`,
  );

  // 4. Size limit: an oversized registration is refused before anything is stored.
  const oversized = await request("/api/v1/lessons/ffffffffffffffffffffffffffffffff", {
    auth: uploader,
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      title: "Live check: oversized (never stored)",
      podcast: "Live check",
      audio: {
        sha256: "f".repeat(64),
        size_bytes: 10 * 1024 ** 3,
        content_type: "audio/mpeg",
        duration_ms: 60_000,
      },
      transcript: { sha256: "f".repeat(64), size_bytes: 1000 },
    }),
  });
  const oversizedCode = await code(oversized);
  record(
    oversized.status === 413 && oversizedCode === "payload_too_large",
    `oversized audio refused (HTTP ${oversized.status}, ${oversizedCode})`,
  );
  const after = await request("/api/v1/lessons/ffffffffffffffffffffffffffffffff", {
    auth: uploader,
  });
  record(
    after.status === 404,
    `nothing was registered for the oversized lesson (HTTP ${after.status})`,
  );

  // 5. R2 is not reachable without credentials.
  if (account) {
    const s3 = await fetch(
      `https://${account}.r2.cloudflarestorage.com/dls-${healthBody.environment}-media`,
      {
        headers: { "User-Agent": USER_AGENT },
      },
    );
    record(
      [400, 401, 403].includes(s3.status),
      `R2 S3 endpoint refuses anonymous listing (HTTP ${s3.status})`,
    );
  }

  // 6. Web app and PWA files (through Access with the monitor token).
  const shell = await request("/", { auth: monitor });
  const html = shell.status === 200 ? await shell.text() : "";
  record(
    shell.status === 200 && html.includes('rel="manifest"') && html.includes("apple-touch-icon"),
    `app shell served with manifest and Apple touch icon links (HTTP ${shell.status})`,
  );
  const headers = shell.headers;
  record(
    (headers.get("content-security-policy") ?? "").includes("frame-ancestors 'none'") &&
      headers.get("x-content-type-options") === "nosniff",
    "security headers (CSP, nosniff) on the app shell",
  );
  const deepLink = await request("/lessons/some-lesson", { auth: monitor });
  record(
    deepLink.status === 200,
    `deep links fall back to the app shell (HTTP ${deepLink.status})`,
  );
  const manifest = await request("/manifest.webmanifest", { auth: monitor });
  let manifestBody = {};
  try {
    manifestBody = await manifest.json();
  } catch {
    // Reported below.
  }
  record(
    manifest.status === 200 &&
      manifestBody.display === "standalone" &&
      manifestBody.start_url === "/" &&
      (manifestBody.icons ?? []).some((icon) => icon.sizes === "512x512"),
    `manifest: standalone, start_url /, 512px icon (HTTP ${manifest.status})`,
  );
  const worker = await request("/sw.js", { auth: monitor });
  const workerType = worker.headers.get("content-type") ?? "";
  record(
    worker.status === 200 &&
      /javascript/.test(workerType) &&
      /no-cache/.test(worker.headers.get("cache-control") ?? ""),
    `service worker served as JavaScript, not cached (HTTP ${worker.status}, ${workerType})`,
  );
  for (const icon of [
    "/icons/apple-touch-icon.png",
    "/icons/icon-192.png",
    "/icons/icon-512.png",
  ]) {
    const response = await request(icon, { auth: monitor });
    record(
      response.status === 200 &&
        (response.headers.get("content-type") ?? "").startsWith("image/png"),
      `icon ${icon} (HTTP ${response.status})`,
    );
  }
  const apiCache = await request("/api/v1/health", { auth: monitor });
  record(
    (apiCache.headers.get("cache-control") ?? "").includes("no-store"),
    "API responses are not cacheable (no-store)",
  );
  return results;
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? "").href) {
  const option = (name) => {
    const index = process.argv.indexOf(name);
    return index === -1 ? undefined : process.argv[index + 1];
  };
  const env = process.env;
  try {
    for (const name of [
      "DLS_UPLOADER_CLIENT_ID",
      "DLS_UPLOADER_CLIENT_SECRET",
      "DLS_MONITOR_CLIENT_ID",
      "DLS_MONITOR_CLIENT_SECRET",
    ]) {
      if (!env[name]) throw new Error(`${name} is not set.`);
    }
    const url = option("--url");
    if (!url) throw new Error("Usage: live-check.mjs --url https://<host> [--lesson <id>]");
    const results = await liveCheck({
      url,
      lesson: option("--lesson"),
      account: env.CLOUDFLARE_ACCOUNT_ID,
      uploader: {
        clientId: env.DLS_UPLOADER_CLIENT_ID,
        clientSecret: env.DLS_UPLOADER_CLIENT_SECRET,
      },
      monitor: { clientId: env.DLS_MONITOR_CLIENT_ID, clientSecret: env.DLS_MONITOR_CLIENT_SECRET },
    });
    for (const { state, message } of results) console.log(`${state.padEnd(5)} ${message}`);
    const failed = results.filter((result) => result.state === "FAIL").length;
    console.log(`\n${results.length - failed} passed, ${failed} failed`);
    process.exit(failed === 0 ? 0 : 1);
  } catch (error) {
    console.error(`Live check failed: ${error.message}`);
    process.exit(1);
  }
}
