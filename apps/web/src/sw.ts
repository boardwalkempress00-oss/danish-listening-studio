/// <reference lib="webworker" />
/**
 * Service worker: makes the app shell (HTML, scripts, styles, icons) available offline.
 *
 * It never handles /api/ requests, so private lesson data, transcripts and audio are not
 * stored by the service worker; downloaded lessons live in the per-user stores managed by
 * the app (see lib/offline.ts). Only successful, same-origin, non-redirected responses are
 * cached, so an Access login page can never be cached as the app.
 */
const sw = self as unknown as ServiceWorkerGlobalScope;
declare const __BUILD_ID__: string;

const SHELL = `dls-shell-${__BUILD_ID__}`;
const STATIC = ["/", "/manifest.webmanifest", "/icons/icon.svg", "/icons/icon-192.png"];

function cacheable(response: Response): boolean {
  return response.ok && response.type === "basic" && !response.redirected;
}

async function precache(): Promise<void> {
  const cache = await caches.open(SHELL);
  const index = await fetch("/", { cache: "no-store", credentials: "same-origin" });
  if (!cacheable(index)) {
    throw new Error("The app shell could not be fetched.");
  }
  const html = await index.clone().text();
  await cache.put("/", index);
  const assets = new Set(
    [...html.matchAll(/(?:src|href)="(\/assets\/[^"]+)"/g)].map((match) => match[1] as string),
  );
  for (const url of [...STATIC.slice(1), ...assets]) {
    const response = await fetch(url, { credentials: "same-origin" });
    if (cacheable(response)) {
      await cache.put(url, response);
    }
  }
}

sw.addEventListener("install", (event) => {
  event.waitUntil(precache().then(() => sw.skipWaiting()));
});

sw.addEventListener("activate", (event) => {
  event.waitUntil(
    (async () => {
      for (const name of await caches.keys()) {
        if (name.startsWith("dls-shell-") && name !== SHELL) {
          await caches.delete(name);
        }
      }
      await sw.clients.claim();
    })(),
  );
});

/** The app is a single page at "/" (hash routes); only that page may replace the shell. */
function isShellPage(url: URL): boolean {
  return url.pathname === "/" || url.pathname === "/index.html";
}

async function networkFirstPage(request: Request): Promise<Response> {
  const cache = await caches.open(SHELL);
  try {
    const response = await fetch(request);
    if (isShellPage(new URL(request.url)) && cacheable(response)) {
      await cache.put("/", response.clone());
    }
    return response;
  } catch {
    return (await cache.match("/")) ?? Response.error();
  }
}

async function cacheFirst(request: Request): Promise<Response> {
  const cache = await caches.open(SHELL);
  const cached = await cache.match(request);
  if (cached !== undefined) {
    return cached;
  }
  const response = await fetch(request);
  if (cacheable(response)) {
    await cache.put(request, response.clone());
  }
  return response;
}

sw.addEventListener("fetch", (event) => {
  const { request } = event;
  const url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== sw.location.origin) {
    return;
  }
  if (
    url.pathname.startsWith("/api/") ||
    url.pathname.startsWith("/cdn-cgi/") ||
    url.pathname === "/sw.js"
  ) {
    // Private data, Cloudflare Access (login, logout) and the worker itself always go to the
    // network untouched.
    return;
  }
  if (request.mode === "navigate") {
    event.respondWith(networkFirstPage(request));
  } else if (url.pathname.startsWith("/assets/") || url.pathname.startsWith("/icons/")) {
    event.respondWith(cacheFirst(request));
  } else if (url.pathname === "/manifest.webmanifest") {
    event.respondWith(cacheFirst(request));
  }
});
