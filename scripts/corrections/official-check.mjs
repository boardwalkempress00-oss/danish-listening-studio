#!/usr/bin/env node

// Verifies Dansk i ørerne lessons against their official episode text and publishes the
// corrections through the owner revision API (ADR 0013, docs/runbooks/official-transcripts.md).
//
//   node scripts/corrections/official-check.mjs --env prod [--episode 101 ...] [--skip-episode 116]
//        [--dry-run] [--force]
//
// Per lesson: official text → plan against the AI transcript → apply to the served version
// (manual corrections kept) → local OPUS-MT English → validation → save (If-Match) → verify.
// Lessons already checked (a local published.json) are skipped unless --force. Working files and
// the official texts stay in data/transcripts/corrections/ (Git-ignored); nothing is printed but
// counts.

import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync, mkdirSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { parseArgs } from "node:util";
import {
  applyCorrections,
  checkDocument,
  serverTranslations,
  withEnglish,
  withOverrides,
} from "./apply.mjs";
import { englishFor, opusTranslate, reviewNotes } from "./english.mjs";
import { planCorrections } from "./plan.mjs";
import { cloudflaredClient, englishOf, publish, saveRounds } from "./publish.mjs";
import {
  episodeNumber,
  episodeUrl,
  extractEpisodeText,
  fetchCached,
  PODCAST,
  SITE,
} from "./source.mjs";

const ROOT = new URL("../../", import.meta.url).pathname;
export const WORK = join(ROOT, "data/transcripts/corrections");
const sha256 = (text) => createHash("sha256").update(text).digest("hex");
const writePrivate = (path, data) =>
  writeFileSync(path, typeof data === "string" ? data : `${JSON.stringify(data, null, 1)}\n`, {
    mode: 0o600,
  });

function originFor(environment) {
  const host = String(
    execFileSync("gh", ["variable", "get", "DLS_APP_HOSTNAME", "--env", environment], {
      cwd: ROOT,
      stdio: ["ignore", "pipe", "ignore"],
    }),
  ).trim();
  if (!/^[a-z0-9.-]+$/u.test(host)) throw new Error(`no app hostname for ${environment}`);
  return `https://${host}`;
}

async function sitemap() {
  const file = join(WORK, "_site/podcast-sitemap.xml");
  // New episodes appear in the sitemap: use a copy at most a day old.
  if (existsSync(file) && Date.now() - statSync(file).mtimeMs > 86_400_000) rmSync(file);
  return fetchCached(`${SITE}/podcast-sitemap.xml`, file);
}

function ownerJson(client, path) {
  const response = client.get(path);
  if (response.status !== 200) throw new Error(`GET ${path}: HTTP ${response.status}`);
  return { data: JSON.parse(response.body), etag: response.etag, text: response.body };
}

/** Checks and corrects one lesson; returns its report entry. */
export async function correctLesson(
  lesson,
  { client, xml, dryRun, force, translate = opusTranslate },
) {
  const number = episodeNumber(lesson.title);
  const dir = join(WORK, lesson.id);
  mkdirSync(dir, { recursive: true, mode: 0o700 });
  const report = { episode: number, title: lesson.title, lesson: lesson.id, status: "skipped" };
  const record = join(dir, "published.json");
  if (existsSync(record) && !force) return { ...report, reason: "already corrected" };
  const url = number === null ? null : episodeUrl(xml, number);
  if (url === null) return { ...report, reason: "no official episode page" };
  report.url = url;
  let official;
  try {
    official = extractEpisodeText(await fetchCached(url, join(dir, "official.html")));
  } catch (error) {
    return { ...report, reason: `official text unavailable: ${error.message}` };
  }
  writePrivate(join(dir, "official.txt"), official);

  const original = ownerJson(client, `/api/v1/lessons/${lesson.id}/transcript?version=original`);
  const served = ownerJson(client, `/api/v1/lessons/${lesson.id}/transcript`);
  const plan = planCorrections(original.data, official);
  Object.assign(report, {
    match: Number(plan.match.toFixed(3)),
    sentences_reviewed: original.data.segments.filter((s) => s.words.length > 0).length,
  });
  if (plan.sentences.length === 0 && plan.match < 0.6) {
    return {
      ...report,
      reason: `the official text does not match the recording (${report.match})`,
    };
  }

  const overridesFile = join(dir, "overrides.json");
  const overrides = existsSync(overridesFile)
    ? JSON.parse(readFileSync(overridesFile, "utf8"))
    : {};
  report.overrides = Object.keys(overrides).length;
  const { document, applied, keptManual, timing } = applyCorrections({
    original: original.data,
    served: served.data,
    sentences: withOverrides(plan.sentences, overrides, original.data),
  });
  const indexes = applied.filter((a) => !a.keepEnglish).map((a) => a.index);
  const english =
    indexes.length > 0
      ? englishFor(translate(document, join(dir, "translate")), indexes)
      : new Map();
  // Reviewed English (1-based sentence number → English) for translation errors.
  const englishFile = join(dir, "english.json");
  const reviewed = existsSync(englishFile) ? JSON.parse(readFileSync(englishFile, "utf8")) : {};
  for (const [number, text] of Object.entries(reviewed)) english.set(Number(number) - 1, text);
  report.english_reviewed = Object.keys(reviewed).length;
  const final = withEnglish(document, english);
  const problems = checkDocument(original.data, final);
  const notes = [];
  for (const index of indexes) {
    if (reviewed[String(index + 1)] !== undefined) continue;
    const found = reviewNotes(final.segments[index].text, englishOf(final.segments[index]));
    if (found.length > 0) notes.push({ sentence: index + 1, notes: found });
  }
  const pending = serverTranslations(original.data, served.data, final);
  Object.assign(report, {
    sentences_corrected: applied.length,
    corrections_wording: plan.counts.wording,
    corrections_form: plan.counts.form,
    english_regenerated: indexes.length,
    english_changed: indexes.filter(
      (i) => englishOf(final.segments[i]) !== englishOf(served.data.segments[i]),
    ).length,
    words_timing_kept: timing.kept + timing.textOnly,
    words_retimed: timing.retimed,
    sentence_times_changed: 0,
    discrepancies: plan.discrepancies,
    kept_manual: keptManual,
    english_review: notes,
    problems,
    server_translations: pending.length,
    served_before: served.etag,
  });
  writePrivate(join(dir, "corrections.json"), applied);
  writePrivate(join(dir, "final.json"), JSON.stringify(final));
  if (problems.length > 0) return { ...report, status: "failed", reason: "validation failed" };
  if (applied.length === 0) {
    writePrivate(record, { at: new Date().toISOString(), served: served.etag, changes: 0 });
    return { ...report, status: "verified", reason: "no corrections needed" };
  }
  if (dryRun) return { ...report, status: "dry-run" };

  const rounds = saveRounds(served.data, final, pending);
  const result = publish(client, lesson.id, served.etag, rounds);
  const expected = sha256(JSON.stringify(final));
  const check = ownerJson(client, `/api/v1/lessons/${lesson.id}/transcript`);
  const originalAfter = ownerJson(
    client,
    `/api/v1/lessons/${lesson.id}/transcript?version=original`,
  );
  const verified =
    result.sha === expected &&
    check.etag === expected &&
    sha256(check.text) === expected &&
    originalAfter.etag === original.etag;
  Object.assign(report, { saves: rounds.length, served_after: result.sha, verified });
  if (!verified) return { ...report, status: "failed", reason: "verification failed" };
  writePrivate(record, {
    at: new Date().toISOString(),
    served: result.sha,
    changes: applied.length,
  });
  return { ...report, status: "published" };
}

async function main() {
  const { values } = parseArgs({
    options: {
      env: { type: "string", default: "prod" },
      episode: { type: "string", multiple: true, default: [] },
      "skip-episode": { type: "string", multiple: true, default: [] },
      "dry-run": { type: "boolean", default: false },
      force: { type: "boolean", default: false },
      report: { type: "string" },
    },
  });
  if (!["dev", "test", "prod"].includes(values.env))
    throw new Error("--env must be dev, test or prod");
  const client = cloudflaredClient(originFor(values.env));
  const signedIn = () => {
    try {
      return client.get("/api/v1/me").status === 200;
    } catch {
      return false;
    }
  };
  if (!signedIn()) {
    console.log("Sign in to Cloudflare Access in the browser window that opens...");
    client.login();
  }
  const me = ownerJson(client, "/api/v1/me").data;
  if (me.role !== "owner") throw new Error("the signed-in identity is not the owner");
  const listed = ownerJson(client, "/api/v1/lessons").data;
  const lessons = (Array.isArray(listed) ? listed : listed.lessons)
    .filter((l) => l.podcast === PODCAST && l.status === "ready")
    .filter(
      (l) => values.episode.length === 0 || values.episode.includes(String(episodeNumber(l.title))),
    )
    .filter((l) => !values["skip-episode"].includes(String(episodeNumber(l.title))))
    .sort((a, b) => (episodeNumber(a.title) ?? 0) - (episodeNumber(b.title) ?? 0));
  const xml = await sitemap();
  const reports = [];
  for (const lesson of lessons) {
    let entry;
    try {
      entry = await correctLesson(lesson, {
        client,
        xml,
        dryRun: values["dry-run"],
        force: values.force,
      });
    } catch (error) {
      entry = { title: lesson.title, lesson: lesson.id, status: "failed", reason: error.message };
    }
    reports.push(entry);
    const counts =
      entry.sentences_corrected === undefined
        ? ""
        : ` ${entry.sentences_corrected}/${entry.sentences_reviewed} sentences, ${entry.discrepancies.length} discrepancies, ${entry.words_retimed} words re-timed`;
    console.log(
      `${entry.status.padEnd(9)} ${lesson.title}${counts}${entry.reason ? ` (${entry.reason})` : ""}`,
    );
  }
  const path =
    values.report ??
    join(WORK, `report-${values.env}-${new Date().toISOString().slice(0, 10)}.json`);
  writePrivate(path, reports);
  console.log(`Report: ${path}`);
  if (reports.some((r) => r.status === "failed")) process.exitCode = 1;
}

if (import.meta.url === `file://${process.argv[1]}`) {
  main().catch((error) => {
    console.error(`official-check: ${error.message}`);
    process.exit(1);
  });
}
