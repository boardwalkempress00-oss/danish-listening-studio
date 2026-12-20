#!/usr/bin/env node

// Verifies processed Dansk i ørerne lessons against their official episode text, locally and
// before upload (ADR 0013, docs/runbooks/official-transcripts.md).
//
//   node scripts/corrections/prepare.mjs [--output-dir data/transcripts] [--force]
//        <audio files or folders>...
//
// Per processed lesson (data/transcripts/lessons/<id>/<profile>/): official text → plan against
// the Whisper transcript → corrected Danish (timestamps kept) → English translated from the
// corrected Danish with the local OPUS-MT model → validation. Writes, next to the lesson:
//   transcript.verified.json  the corrected bilingual transcript (uploaded as the served version)
//   verification.json         status "verified" or "pending" with the reason (no transcript text)
// `audio-processor upload --require-verification` then publishes verified lessons in one upload
// and keeps pending ones back. No network access except danskioererne.dk, no sign-in, no
// Workers AI. Lessons corrected earlier in the app (a published.json) are never touched.

import { createHash } from "node:crypto";
import { existsSync, mkdirSync, readdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { basename, extname, join, resolve } from "node:path";
import { parseArgs } from "node:util";
import { applyCorrections, checkDocument, withEnglish, withOverrides } from "./apply.mjs";
import { fixNames, opusTranslate, reviewNotes } from "./english.mjs";
import { planCorrections } from "./plan.mjs";
import { episodeNumber, episodeUrl, extractEpisodeText, fetchCached, sitemap } from "./source.mjs";

const ROOT = new URL("../../", import.meta.url).pathname;
export const AUDIO_EXTENSIONS = new Set([".mp3", ".m4a", ".aac", ".wav", ".flac"]);
export const VERIFIED_FILE = "transcript.verified.json";
export const VERIFICATION_FILE = "verification.json";
const MINIMUM_MATCH = 0.6;

const sha256 = (data) => createHash("sha256").update(data).digest("hex");
const writePrivate = (path, data) =>
  writeFileSync(path, typeof data === "string" ? data : `${JSON.stringify(data, null, 1)}\n`, {
    mode: 0o600,
  });
const readJson = (path, fallback) =>
  existsSync(path) ? JSON.parse(readFileSync(path, "utf8")) : fallback;

/** Audio files among `inputs` (folders searched recursively), sorted. */
export function audioFiles(inputs) {
  const found = [];
  const visit = (path) => {
    if (statSync(path).isDirectory()) {
      for (const name of readdirSync(path)) if (!name.startsWith(".")) visit(join(path, name));
    } else if (AUDIO_EXTENSIONS.has(extname(path).toLowerCase())) {
      found.push(resolve(path));
    }
  };
  for (const input of inputs) visit(input);
  return found.sort();
}

/** Processed (translated) lesson folders of the recording with this lesson ID. */
export function lessonFolders(outputDir, lessonId) {
  const dir = join(outputDir, "lessons", lessonId);
  if (!existsSync(dir)) return [];
  return readdirSync(dir)
    .map((name) => join(dir, name))
    .filter((path) => existsSync(join(path, "manifest.json")))
    .filter((path) => existsSync(join(path, "transcript.json")));
}

/**
 * Checks one processed lesson folder; writes its verification and returns a report entry
 * (counts only). `work` holds the private per-lesson files (official text, overrides, report).
 */
export async function verifyLesson({
  folder,
  title,
  lessonId,
  work,
  xml,
  force = false,
  translate = opusTranslate,
  fetchPage = fetchCached,
}) {
  const report = { title, lesson: lessonId, status: "pending" };
  const lessonWork = join(work, lessonId);
  if (existsSync(join(lessonWork, "published.json"))) {
    return { ...report, status: "skipped", reason: "already corrected in the app" };
  }
  mkdirSync(lessonWork, { recursive: true, mode: 0o700 });
  const manifest = JSON.parse(readFileSync(join(folder, "manifest.json"), "utf8"));
  const record = readJson(join(folder, VERIFICATION_FILE), null);
  if (
    !force &&
    record?.status === "verified" &&
    record.transcript_sha256 === manifest.transcript_sha256
  ) {
    return { ...report, status: "skipped", reason: "already verified" };
  }
  const pending = (reason) => {
    writePrivate(join(folder, VERIFICATION_FILE), {
      record_version: 1,
      status: "pending",
      reason,
      checked_at: new Date().toISOString(),
      transcript_sha256: manifest.transcript_sha256,
    });
    return { ...report, reason };
  };

  const number = episodeNumber(title);
  if (number === null) return pending("no episode number in the file name");
  const url = episodeUrl(xml, number);
  if (url === null) return pending("no official episode page yet");
  let official;
  try {
    official = extractEpisodeText(await fetchPage(url, join(lessonWork, "official.html")));
  } catch (error) {
    return pending(`official text unavailable: ${error.message}`);
  }
  writePrivate(join(lessonWork, "official.txt"), official);

  const original = JSON.parse(readFileSync(join(folder, "transcript.json"), "utf8"));
  const plan = planCorrections(original, official, { minimumMatch: MINIMUM_MATCH });
  report.match = Number(plan.match.toFixed(3));
  if (plan.match < MINIMUM_MATCH) {
    return pending(`the official text does not match the recording (${report.match})`);
  }
  const overrides = readJson(join(lessonWork, "overrides.json"), {});
  const { document, applied, timing } = applyCorrections({
    original,
    served: original,
    sentences: withOverrides(plan.sentences, overrides, original),
  });

  // English from the corrected Danish, for every sentence, with the pipeline's own model.
  const translated = translate(document, join(lessonWork, "translate"));
  const english = new Map();
  translated.segments.forEach((segment, index) => {
    const text = segment.translations.en?.text;
    if (text !== undefined) english.set(index, fixNames(text));
  });
  const reviewed = readJson(join(lessonWork, "english.json"), {});
  for (const [sentence, text] of Object.entries(reviewed)) english.set(Number(sentence) - 1, text);
  const final = withEnglish(document, english);
  const problems = checkDocument(original, final);
  const notes = applied
    .filter(({ index }) => reviewed[String(index + 1)] === undefined)
    .map(({ index }) => ({
      sentence: index + 1,
      notes: reviewNotes(
        final.segments[index].text,
        final.segments[index].translations.en?.text ?? "",
      ),
    }))
    .filter((entry) => entry.notes.length > 0);
  Object.assign(report, {
    url,
    sentences_reviewed: original.segments.filter((s) => s.words.length > 0).length,
    sentences_corrected: applied.length,
    corrections_wording: plan.counts.wording,
    corrections_form: plan.counts.form,
    english_translated: english.size,
    english_changed: final.segments.filter(
      (s, i) => s.translations.en?.text !== original.segments[i].translations.en?.text,
    ).length,
    words_timing_kept: timing.kept + timing.textOnly,
    words_retimed: timing.retimed,
    overrides: Object.keys(overrides).length,
    english_reviewed: Object.keys(reviewed).length,
    discrepancies: plan.discrepancies,
    english_review: notes,
    problems,
  });
  writePrivate(join(lessonWork, "local-check.json"), report);
  if (problems.length > 0) return pending("the corrected transcript failed validation");

  const bytes = JSON.stringify(final);
  writePrivate(join(folder, VERIFIED_FILE), bytes);
  writePrivate(join(folder, VERIFICATION_FILE), {
    record_version: 1,
    status: "verified",
    reason: null,
    checked_at: new Date().toISOString(),
    transcript_sha256: manifest.transcript_sha256,
    verified_sha256: sha256(bytes),
  });
  return { ...report, status: "verified" };
}

async function main() {
  const { values, positionals } = parseArgs({
    allowPositionals: true,
    options: {
      "output-dir": { type: "string", default: join(ROOT, "data/transcripts") },
      force: { type: "boolean", default: false },
    },
  });
  if (positionals.length === 0) throw new Error("name the audio files or folders to check");
  const outputDir = resolve(values["output-dir"]);
  const work = join(outputDir, "corrections");
  let xml = null;
  const entries = [];
  for (const audio of audioFiles(positionals)) {
    const lessonId = sha256(readFileSync(audio)).slice(0, 32);
    const title = basename(audio, extname(audio));
    const folders = lessonFolders(outputDir, lessonId);
    if (folders.length === 0) {
      entries.push({ title, lesson: lessonId, status: "not_processed" });
      continue;
    }
    for (const folder of folders) {
      let entry;
      try {
        xml ??= await sitemap(join(work, "_site/podcast-sitemap.xml"));
        entry = await verifyLesson({ folder, title, lessonId, work, xml, force: values.force });
      } catch (error) {
        entry = { title, lesson: lessonId, status: "failed", reason: error.message };
      }
      entries.push(entry);
    }
  }
  for (const entry of entries) {
    const counts =
      entry.sentences_corrected === undefined
        ? ""
        : ` ${entry.sentences_corrected}/${entry.sentences_reviewed} sentences corrected, ${entry.discrepancies.length} differences kept as spoken`;
    console.log(
      `${entry.status.padEnd(13)} ${entry.title}${counts}${entry.reason ? ` (${entry.reason})` : ""}`,
    );
  }
  const path = join(work, `prepare-${new Date().toISOString().replaceAll(":", "")}.json`);
  writePrivate(path, entries);
  console.log(`Report: ${path}`);
  if (entries.some((entry) => entry.status === "failed")) process.exitCode = 1;
}

if (import.meta.url === `file://${process.argv[1]}`) {
  main().catch((error) => {
    console.error(`prepare: ${error.message}`);
    process.exit(1);
  });
}
