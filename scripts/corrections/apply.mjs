// Applies planned corrections to the served transcript with the app's own re-timing rules, and
// checks the result exactly as the API will (ADR 0011, 0013).

import {
  containsSpeechText,
  danishOf,
  editProblems,
  planRetranslation,
  validateTranscript,
  withDanishText,
  withEnglishText,
} from "../../packages/shared/src/index.ts";

const sameSegment = (a, b) => JSON.stringify(a) === JSON.stringify(b);

/**
 * Corrects `served` (the version PROD serves) with `sentences` planned on `original` (the
 * uploaded AI transcript). Sentences the owner already corrected by hand are kept as they are.
 */
export function applyCorrections({ original, served, sentences }) {
  const document = structuredClone(served);
  const applied = [];
  const keptManual = [];
  const timing = { kept: 0, textOnly: 0, retimed: 0 };
  for (const { index, from, to, override = false } of sentences) {
    const uploaded = original.segments[index];
    const next = withDanishText(uploaded, to);
    const before = served.segments[index];
    // A sentence this check already saved in an interrupted run is redone; any other change of
    // the served sentence is the owner's own correction and is kept.
    const ours = danishOf(before) === danishOf(next);
    const manual = !sameSegment(before, uploaded) && !ours;
    if (manual && !override) {
      keptManual.push({ sentence: index + 1, manual: before.text, proposed: to });
      continue;
    }
    if (manual) {
      // A reviewed override of a sentence the owner corrected: applied to the owner's version,
      // whose timing and English stay.
      const onManual = withDanishText(before, to);
      if (onManual.start_ms !== before.start_ms || onManual.end_ms !== before.end_ms) {
        throw new Error(`sentence ${index + 1}: sentence times would change`);
      }
      document.segments[index] = onManual;
      applied.push({ index, from: before.text, to: onManual.text, keepEnglish: true });
      continue;
    }
    if (next.start_ms !== uploaded.start_ms || next.end_ms !== uploaded.end_ms) {
      throw new Error(`sentence ${index + 1}: sentence times would change`);
    }
    const old = new Map(uploaded.words.map((w) => [`${w.start_ms}-${w.end_ms}`, w]));
    for (const word of next.words) {
      const match = old.get(`${word.start_ms}-${word.end_ms}`);
      if (match === undefined) timing.retimed++;
      else if (match.text === word.text && match.probability === word.probability) timing.kept++;
      else timing.textOnly++;
    }
    document.segments[index] = next;
    applied.push({ index, from, to: next.text });
  }
  return { document, applied, keptManual, timing };
}

/** `document` with new English for the given sentences. */
export function withEnglish(document, english) {
  const result = structuredClone(document);
  for (const [index, text] of english) {
    result.segments[index] = withEnglishText(result.segments[index], text);
  }
  return result;
}

/** Problems the API would report for `document` as a correction of `original` (empty: fine). */
export function checkDocument(original, document) {
  const valid = validateTranscript(document);
  return valid.ok ? editProblems(original, document) : valid.errors;
}

const englishText = (segment) => segment.translations.en?.text ?? "";

/**
 * Sentences the API may machine-translate when `document` is saved over `served`: those of the
 * current rule, plus those of the earlier rule, which also counted a change of punctuation or
 * capitals as new Danish. Saving a superset in rounds is safe with either API version.
 */
export function serverTranslations(original, served, document) {
  const sentences = new Set(planRetranslation(original, served, document).sentences);
  document.segments.forEach((segment, index) => {
    const before = served.segments[index];
    const danish = danishOf(segment);
    if (danish === danishOf(before) || englishText(segment) !== englishText(before)) return;
    if (!containsSpeechText(danish)) return;
    const uploaded = original.segments[index];
    if (danish === danishOf(uploaded) && englishText(uploaded) !== "") return;
    sentences.add(index);
  });
  return [...sentences].sort((a, b) => a - b);
}

/**
 * Reviewed per-sentence decisions (1-based sentence number → Danish text, or null to keep the
 * sentence unchanged), for article errors no rule can detect, such as a typo in a name. An
 * override also applies to a sentence the owner corrected, on top of the owner's version.
 */
export function withOverrides(sentences, overrides, original) {
  const byIndex = new Map(sentences.map((s) => [s.index, s]));
  for (const [number, text] of Object.entries(overrides ?? {})) {
    const index = Number(number) - 1;
    const segment = original.segments[index];
    if (segment === undefined || segment.words.length === 0) {
      throw new Error(`override for sentence ${number}: no such spoken sentence`);
    }
    if (text === null) byIndex.delete(index);
    else {
      const from = segment.words.map((w) => w.text).join(" ");
      byIndex.set(index, { index, from, to: text, override: true });
    }
  }
  return [...byIndex.values()].sort((a, b) => a.index - b.index);
}
