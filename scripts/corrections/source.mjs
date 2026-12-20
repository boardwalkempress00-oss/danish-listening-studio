// Official episode texts from danskioererne.dk (ADR 0013).
//
// The site allows crawling (robots.txt: "Disallow:" empty) and shows each episode's text publicly
// on its page. Pages are fetched one at a time with a pause, cached in the Git-ignored data
// folder, and used only as a private linguistic reference: never committed, logged or published.

import { existsSync, mkdirSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs";
import { dirname } from "node:path";

export const SITE = "https://danskioererne.dk";
export const PODCAST = "Dansk i ørerne";
const USER_AGENT = "DanishListeningStudio/1.0 (private study tool)";
const PAUSE_MS = 2_000;

/** The episode number of a lesson title such as "#116 Digitalisering". */
export function episodeNumber(title) {
  const match = /^#(\d{1,4})\b/u.exec(title.trim());
  return match === null ? null : Number(match[1]);
}

/** The episode page for `number` listed in the podcast sitemap, or null. */
export function episodeUrl(sitemapXml, number) {
  for (const [, url] of sitemapXml.matchAll(/<loc>([^<]+)<\/loc>/gu)) {
    if (new RegExp(`/podcast/${number}-[^/]+/?$`, "u").test(url)) return url;
  }
  return null;
}

const ENTITIES = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " " };

function decode(text) {
  return text
    .replace(/&#(\d+);/gu, (_, code) => String.fromCodePoint(Number(code)))
    .replace(/&#x([0-9a-f]+);/giu, (_, code) => String.fromCodePoint(Number.parseInt(code, 16)))
    .replace(/&([a-z]+);/giu, (entity, name) => ENTITIES[name.toLowerCase()] ?? entity)
    .replace(/&rsquo;/gu, "’")
    .replace(/&ldquo;|&rdquo;/gu, "”");
}

/**
 * The episode text of an episode page: the paragraphs of the article body (before the comments).
 * Throws when the page has no article body or too little text, so a changed site layout never
 * produces a wrong reference.
 */
export function extractEpisodeText(html) {
  const start = html.indexOf('class="secondline-themes-blog-single-excerpt"');
  if (start < 0) throw new Error("the page has no episode text");
  const endMarker = html.indexOf('id="comments"', start);
  const body = html.slice(start, endMarker < 0 ? undefined : endMarker);
  const paragraphs = [...body.matchAll(/<(p|h[1-6]|li)\b[^>]*>([\s\S]*?)<\/\1>/gu)]
    .map(([, , inner]) =>
      decode(inner.replace(/<[^>]+>/gu, ""))
        .replace(/\s+/gu, " ")
        .trim(),
    )
    .filter((text) => text.length > 0);
  const text = paragraphs.join("\n\n");
  if (text.split(/\s+/u).length < 100) throw new Error("the episode text is too short");
  return text;
}

/** Fetches `url` once into `cacheFile` (politely: one request at a time, with a pause). */
export async function fetchCached(
  url,
  cacheFile,
  { fetch = globalThis.fetch, pause = PAUSE_MS } = {},
) {
  if (existsSync(cacheFile)) return readFileSync(cacheFile, "utf8");
  if (!url.startsWith(`${SITE}/`)) throw new Error(`refusing to fetch outside ${SITE}`);
  await new Promise((resolve) => setTimeout(resolve, pause));
  const response = await fetch(url, { headers: { "User-Agent": USER_AGENT }, redirect: "follow" });
  if (!response.ok) throw new Error(`HTTP ${response.status} for ${url}`);
  const text = await response.text();
  mkdirSync(dirname(cacheFile), { recursive: true });
  writeFileSync(cacheFile, text, { mode: 0o600 });
  return text;
}

/** The podcast sitemap, refreshed once a day (new episodes appear there). */
export function sitemap(cacheFile, options) {
  if (existsSync(cacheFile) && Date.now() - statSync(cacheFile).mtimeMs > 86_400_000) {
    rmSync(cacheFile);
  }
  return fetchCached(`${SITE}/podcast-sitemap.xml`, cacheFile, options);
}
