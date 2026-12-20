// English for corrected sentences: the pinned local OPUS-MT model (the same one that translated
// the lessons), run offline through the audio processor, then reviewed (ADR 0013).

import { execFileSync } from "node:child_process";
import { mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const ROOT = new URL("../../", import.meta.url).pathname;

/** Proper names OPUS-MT translates or misspells. */
const NAMES = [
  [/[“”"]?(?:Danish|Dance) in the ears[“”"]?/giu, "“Dansk i ørerne”"],
  [/\bDansk i ørene\b/gu, "Dansk i ørerne"],
];

/** English with known name errors fixed. */
export function fixNames(english) {
  return NAMES.reduce((text, [pattern, name]) => text.replace(pattern, name), english).trim();
}

/** Danish names with an English form (stem → English stems that count as present). */
const ENGLISH_NAMES = new Map(
  Object.entries({
    danmark: ["denmark", "danish", "dane"],
    dansk: ["danish", "denmark", "dane"],
    grønland: ["greenland"],
    københavn: ["copenhagen"],
    norge: ["norway", "norwegian"],
    sverige: ["sweden", "swedish"],
    tyskland: ["germany", "german"],
    island: ["iceland"],
    færøerne: ["faroe"],
    europa: ["europe"],
    afrika: ["africa"],
    brasilien: ["brazil"],
    grækenland: ["greece", "greek"],
    storbritannien: ["britain", "british", "uk"],
    frankrig: ["france", "french"],
    spanien: ["spain", "spanish"],
    italien: ["italy", "italian"],
    rusland: ["russia", "russian"],
    kina: ["china", "chinese"],
    usa: ["usa", "us", "united states", "america"],
    mærsk: ["maersk", "mærsk"],
    folketinget: ["parliament", "folketing"],
    folkeparti: ["party"],
    olympiske: ["olympic"],
    lege: ["games", "olympic"],
    slot: ["castle", "palace"],
    skat: ["tax"],
    kong: ["king"],
    dronning: ["queen"],
    anden: ["second"],
    verdenskrig: ["war"],
    venstre: ["venstre", "liberal", "left"],
    konservative: ["conservative"],
    socialdemokratiet: ["social democra"],
    fyn: ["funen", "fyn"],
    jylland: ["jutland"],
    sjælland: ["zealand"],
  }),
);

/**
 * Translations to look at: a capitalized Danish name (not starting a sentence) missing from the
 * English, or English far shorter or longer than the Danish.
 */
export function reviewNotes(danish, english) {
  const notes = [];
  const lower = english.toLowerCase();
  const words = danish.split(/\s+/u);
  for (const [k, word] of words.entries()) {
    if (k === 0 || /[.!?:]["”]?$/u.test(words[k - 1])) continue;
    const name = word.replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu, "");
    if (name.length < 3 || name[0] !== name[0].toUpperCase() || /^\d/u.test(name)) continue;
    const stem = name.replace(/(s|ens|ets|en|et)$/u, "").toLowerCase();
    const known = [...ENGLISH_NAMES].find(([danishName]) => stem.startsWith(danishName));
    if (known?.[1].some((form) => lower.includes(form))) continue;
    if (!lower.includes(stem.slice(0, Math.max(3, stem.length - 1)))) {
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
