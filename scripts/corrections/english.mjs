// English for corrected sentences: the pinned local OPUS-MT model (the same one that translated
// the lessons), run offline through the audio processor, then reviewed (ADR 0013).

import { execFileSync } from "node:child_process";
import { mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const ROOT = new URL("../../", import.meta.url).pathname;

/** Proper names OPUS-MT translates or misspells. */
const NAMES = [
  [/[“”"]?Danish in the ears[“”"]?/giu, "“Dansk i ørerne”"],
  [/\bDansk i ørene\b/gu, "Dansk i ørerne"],
];

/** English with known name errors fixed. */
export function fixNames(english) {
  return NAMES.reduce((text, [pattern, name]) => text.replace(pattern, name), english).trim();
}

/**
 * Translations to look at: a capitalized Danish name (not the first word) missing from the
 * English, or English far shorter or longer than the Danish.
 */
export function reviewNotes(danish, english) {
  const notes = [];
  const words = danish.split(/\s+/u).slice(1);
  for (const word of words) {
    const name = word.replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu, "");
    if (name.length < 3 || name[0] !== name[0].toUpperCase() || /^\d/u.test(name)) continue;
    const stem = name.replace(/(s|ens|ets|en|et)$/u, "").toLowerCase();
    if (!english.toLowerCase().includes(stem.slice(0, Math.max(3, stem.length - 1)))) {
      notes.push(`name "${name}" missing from the English`);
    }
  }
  const ratio = english.length / Math.max(1, danish.length);
  if (ratio < 0.5 || ratio > 2) notes.push(`length ratio ${ratio.toFixed(2)}`);
  return notes;
}

/** Runs `audio-processor translate` (offline, pinned model) on a Danish-only copy. */
export function opusTranslate(document, workDir, { run = execFileSync } = {}) {
  mkdirSync(workDir, { recursive: true });
  const input = join(workDir, "danish-only.json");
  const output = join(workDir, "translated.json");
  rmSync(output, { force: true });
  const danish = structuredClone(document);
  for (const segment of danish.segments) segment.translations = {};
  writeFileSync(input, JSON.stringify(danish), { mode: 0o600 });
  run(
    "uv",
    [
      "run",
      "--locked",
      "--project",
      join(ROOT, "tools/audio-processor"),
      "--extra",
      "translate",
      "audio-processor",
      "translate",
      input,
      "--output",
      output,
      "--quiet",
    ],
    { stdio: ["ignore", "ignore", "inherit"] },
  );
  const translated = JSON.parse(readFileSync(output, "utf8"));
  rmSync(input, { force: true });
  return translated;
}

/** English (fixed names) for `indexes`, from a translated copy of the document. */
export function englishFor(translated, indexes) {
  return new Map(
    indexes.map((index) => [
      index,
      fixNames(translated.segments[index].translations.en?.text ?? ""),
    ]),
  );
}
