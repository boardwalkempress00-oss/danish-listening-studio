/**
 * Manual transcript corrections (owner edits in the web app).
 *
 * Rules, shared by the editor and the API:
 * - Sentences (segments) keep their number, IDs and start/end times. Only their Danish text,
 *   words and translations change.
 * - The Danish text of an edited sentence is its words joined by single spaces, so sentence text
 *   and word highlighting always agree.
 * - Words are re-timed by `alignWords` against the sentence's previous words: unchanged words
 *   keep their timestamps and confidence exactly; corrected words keep the time of the words they
 *   replace; inserted words take the pause they were typed into. New timings never leave the
 *   time of the words they replace (or the pause between neighbours), so they stay inside the
 *   sentence, in order and without new overlaps. Re-timed words get `probability: null`, which
 *   marks them as not measured by speech recognition.
 */
import type { Transcript, TranscriptSegment, TranscriptWord } from "./transcript.ts";
import { containsSpeechText } from "./transcript.ts";

/** The translation language the app shows and requires. */
export const EDIT_TRANSLATION_LANGUAGE = "en";

/** Splits text into words at whitespace. */
export function tokenize(text: string): string[] {
  return text.split(/\s+/u).filter((token) => token.length > 0);
}

/**
 * Whitespace-normalized comparison of a sentence's text and its words. A sentence without
 * speech (music or noise markers) has no words.
 */
export function textMatchesWords(segment: Pick<TranscriptSegment, "text" | "words">): boolean {
  if (segment.words.length === 0) {
    return !containsSpeechText(segment.text);
  }
  return (
    tokenize(segment.text).join(" ") ===
    tokenize(segment.words.map((word) => word.text).join(" ")).join(" ")
  );
}

/** Words for `tokens` dividing [start, end] in proportion to their length (no gaps). */
function spread(tokens: readonly string[], start: number, end: number): TranscriptWord[] {
  const weights = tokens.map((token) => Math.max(1, [...token].length));
  const total = weights.reduce((sum, weight) => sum + weight, 0);
  const length = Math.max(0, end - start);
  let done = 0;
  return tokens.map((text, index) => {
    const from = start + Math.round((length * done) / total);
    done += weights[index] as number;
    const to = start + Math.round((length * done) / total);
    return { text, start_ms: from, end_ms: to, probability: null };
  });
}

const letters = (text: string): number => Math.max(1, [...text.trim()].length);

/**
 * Words for `tokens` replacing `olds`, timed by character position: the replaced words' letters
 * are laid out over their own time spans (pauses between them stay pauses), and each new word
 * takes the time of the letters at its relative position. A split word divides the old word's
 * time, merged words take the time of both, and words are never placed into a pause.
 */
function interpolate(olds: readonly TranscriptWord[], tokens: readonly string[]): TranscriptWord[] {
  const lengths = olds.map((word) => letters(word.text));
  const total = lengths.reduce((sum, length) => sum + length, 0);
  const newLengths = tokens.map(letters);
  const newTotal = newLengths.reduce((sum, length) => sum + length, 0);
  /** Time at letter position `p`; at a boundary, "end" gives the earlier word's end. */
  const at = (p: number, bias: "start" | "end"): number => {
    let offset = 0;
    for (let i = 0; i < olds.length; i += 1) {
      const length = lengths[i] as number;
      const word = olds[i] as TranscriptWord;
      const last = i === olds.length - 1;
      if (p < offset + length || (p === offset + length && (bias === "end" || last))) {
        return Math.round(word.start_ms + ((word.end_ms - word.start_ms) * (p - offset)) / length);
      }
      offset += length;
    }
    return (olds[olds.length - 1] as TranscriptWord).end_ms;
  };
  const result: TranscriptWord[] = [];
  let done = 0;
  tokens.forEach((text, index) => {
    const from = (done * total) / newTotal;
    done += newLengths[index] as number;
    const to = index === tokens.length - 1 ? total : (done * total) / newTotal;
    const previous = result[result.length - 1];
    // No overlaps among the new words: each starts after the previous one ends.
    const start = Math.max(at(from, "start"), previous?.end_ms ?? Number.NEGATIVE_INFINITY);
    result.push({
      text,
      start_ms: start,
      end_ms: Math.max(start, at(to, "end")),
      probability: null,
    });
  });
  return result;
}

type Op =
  | { kind: "keep"; old: number; token: number }
  | { kind: "change"; old: number[]; tokens: number[] };

/** Minimal edit script between the old words and the new tokens (exact text matches are kept). */
function diff(old: readonly string[], tokens: readonly string[]): Op[] {
  const n = old.length;
  const m = tokens.length;
  // cost[i][j]: edits to turn old[i..] into tokens[j..].
  const cost: number[][] = Array.from({ length: n + 1 }, () => new Array<number>(m + 1).fill(0));
  for (let i = n; i >= 0; i -= 1) {
    for (let j = m; j >= 0; j -= 1) {
      const row = cost[i] as number[];
      if (i === n) row[j] = m - j;
      else if (j === m) row[j] = n - i;
      else {
        const next = cost[i + 1] as number[];
        const same = old[i] === tokens[j] ? (next[j + 1] as number) : Number.POSITIVE_INFINITY;
        row[j] = Math.min(
          same,
          1 + (next[j + 1] as number),
          1 + (next[j] as number),
          1 + (row[j + 1] as number),
        );
      }
    }
  }
  const ops: Op[] = [];
  const pending = { old: [] as number[], tokens: [] as number[] };
  const flush = () => {
    if (pending.old.length > 0 || pending.tokens.length > 0) {
      ops.push({ kind: "change", old: pending.old.splice(0), tokens: pending.tokens.splice(0) });
    }
  };
  let i = 0;
  let j = 0;
  while (i < n || j < m) {
    const here = (cost[i] as number[])[j] as number;
    if (i < n && j < m && old[i] === tokens[j] && here === (cost[i + 1] as number[])[j + 1]) {
      flush();
      ops.push({ kind: "keep", old: i, token: j });
      i += 1;
      j += 1;
    } else if (i < n && j < m && here === 1 + ((cost[i + 1] as number[])[j + 1] as number)) {
      pending.old.push(i);
      pending.tokens.push(j);
      i += 1;
      j += 1;
    } else if (i < n && here === 1 + ((cost[i + 1] as number[])[j] as number)) {
      pending.old.push(i);
      i += 1;
    } else {
      pending.tokens.push(j);
      j += 1;
    }
  }
  flush();
  return ops;
}

/**
 * Words for `text`, timed against the sentence's current `words` (see the module rules).
 * `bounds` is the sentence's time span, used when words are typed into an empty sentence or at
 * its edges.
 */
export function alignWords(
  words: readonly TranscriptWord[],
  text: string,
  bounds: { start_ms: number; end_ms: number },
): TranscriptWord[] {
  const tokens = tokenize(text);
  const old = words.map((word) => word.text.trim());
  const result: TranscriptWord[] = [];
  const ops = diff(old, tokens);
  ops.forEach((op, index) => {
    if (op.kind === "keep") {
      result.push({ ...(words[op.old] as TranscriptWord) });
      return;
    }
    const added = op.tokens.map((t) => tokens[t] as string);
    if (added.length === 0) return;
    const olds = op.old.map((o) => words[o] as TranscriptWord);
    const resegmented = olds.map((word) => word.text.trim()).join("") === added.join("");
    if (op.old.length === added.length && !resegmented) {
      // Corrections word for word: each keeps the timing of the word it replaces.
      op.old.forEach((o, k) => {
        const before = words[o] as TranscriptWord;
        result.push({ ...before, text: added[k] as string, probability: null });
      });
      return;
    }
    if (olds.length > 0) {
      // Split, merged or re-spaced words, or a different number of words.
      result.push(...interpolate(olds, added));
      return;
    }
    // Inserted between neighbours: the pause between them (a point if there is none).
    const previous = result[result.length - 1];
    const following = ops
      .slice(index + 1)
      .map((next) => (next.kind === "keep" ? next.old : next.old[0]))
      .find((o) => o !== undefined);
    const end =
      following === undefined ? bounds.end_ms : (words[following] as TranscriptWord).start_ms;
    const after = previous === undefined ? bounds.start_ms : previous.end_ms;
    const notBefore = previous === undefined ? bounds.start_ms : previous.start_ms;
    const start = Math.min(Math.max(Math.min(after, end), notBefore), end);
    result.push(...spread(added, start, end));
  });
  return result;
}

/** A sentence with corrected Danish text, its words re-timed against `segment`'s words. */
export function withDanishText(segment: TranscriptSegment, text: string): TranscriptSegment {
  const tokens = tokenize(text);
  if (!tokens.some(containsSpeechText)) {
    // Music or noise markers carry no words.
    return { ...segment, text: tokens.join(" "), words: [] };
  }
  const words = alignWords(segment.words, text, segment);
  return { ...segment, text: words.map((word) => word.text).join(" "), words };
}

/** A sentence with a corrected English translation. */
export function withEnglishText(segment: TranscriptSegment, text: string): TranscriptSegment {
  const { [EDIT_TRANSLATION_LANGUAGE]: _previous, ...others } = segment.translations;
  const english = text.trim();
  // An empty translation is left out (the contract forbids empty text); speech then fails the
  // "English translation is empty" rule with a clear message.
  return {
    ...segment,
    translations:
      english === "" ? others : { ...others, [EDIT_TRANSLATION_LANGUAGE]: { text: english } },
  };
}

function sameWords(a: readonly TranscriptWord[], b: readonly TranscriptWord[]): boolean {
  return (
    a.length === b.length &&
    a.every((word, index) => {
      const other = b[index] as TranscriptWord;
      return (
        word.text === other.text &&
        word.start_ms === other.start_ms &&
        word.end_ms === other.end_ms &&
        word.probability === other.probability
      );
    })
  );
}

function sameTranslations(
  a: TranscriptSegment["translations"],
  b: TranscriptSegment["translations"],
): boolean {
  const keys = Object.keys(a);
  return (
    keys.length === Object.keys(b).length && keys.every((key) => a[key]?.text === b[key]?.text)
  );
}

/** Whether a sentence differs from `original` in text, words or translations. */
export function segmentChanged(original: TranscriptSegment, edited: TranscriptSegment): boolean {
  return (
    original.text !== edited.text ||
    !sameWords(original.words, edited.words) ||
    !sameTranslations(original.translations, edited.translations)
  );
}

/** A sentence's Danish text, with whitespace normalized for comparison and translation. */
export function danishOf(segment: TranscriptSegment): string {
  return tokenize(segment.text).join(" ");
}

/**
 * What a sentence says, for deciding whether its English must be translated again.
 *
 * Ignored, because they do not change what an English translation describes: commas, quotes,
 * dashes, hyphens, spacing, and the capital letter that starts a sentence. Kept, because they
 * can change the meaning: the words themselves, question and exclamation marks, capitals inside
 * a sentence ("venstre" or the party "Venstre"), and punctuation between digits ("2,5", "4-6").
 */
export function meaningOf(segment: TranscriptSegment): string {
  const words: string[] = [];
  let sentenceStart = true;
  for (const token of tokenize(segment.text)) {
    const text = token.normalize("NFC");
    const chars = [...text];
    const digit = (k: number) => /\p{N}/u.test(chars[k] ?? "");
    const core = chars
      .filter(
        (ch, k) =>
          /[\p{L}\p{N}%]/u.test(ch) || (/[.,:\-–]/u.test(ch) && digit(k - 1) && digit(k + 1)),
      )
      .join("");
    if (core !== "") {
      words.push(sentenceStart ? core.charAt(0).toLowerCase() + core.slice(1) : core);
    }
    const end = /[.!?:]["”’»)]*$/u.exec(text);
    if (end !== null) {
      if (/[!?]/u.test(end[0])) words.push(end[0].includes("?") ? "?" : "!");
      sentenceStart = true;
    } else if (core !== "") {
      sentenceStart = false;
    }
  }
  return words.join(" ");
}

function englishOf(segment: TranscriptSegment): string {
  return segment.translations[EDIT_TRANSLATION_LANGUAGE]?.text ?? "";
}

export interface RetranslationPlan {
  /** The correction, with English settled wherever no machine translation is needed. */
  document: Transcript;
  /** Sentences (indexes) whose English must be translated from their corrected Danish. */
  sentences: number[];
}

/**
 * Which corrected sentences need new English, so a save never keeps English that describes
 * Danish that is no longer there.
 *
 * A sentence needs it when its Danish words differ from `base` (the version the edit started
 * from) while its English is still `base`'s: only the Danish was corrected. Corrections that
 * do not change the meaning (`meaningOf`), such as a comma or a sentence's first capital, keep
 * the English. English the owner wrote
 * is kept. When the Danish is back to the uploaded `original`, its original English is used
 * instead of a new translation; when no speech is left, the English is removed.
 */
export function planRetranslation(
  original: Transcript,
  base: Transcript,
  edited: Transcript,
): RetranslationPlan {
  const sentences: number[] = [];
  if (
    original.segments.length !== edited.segments.length ||
    base.segments.length !== edited.segments.length
  ) {
    return { document: edited, sentences };
  }
  const segments = edited.segments.map((segment, index) => {
    const before = base.segments[index] as TranscriptSegment;
    const danish = danishOf(segment);
    if (meaningOf(segment) === meaningOf(before) || englishOf(segment) !== englishOf(before)) {
      return segment;
    }
    if (!containsSpeechText(danish)) {
      return withEnglishText(segment, "");
    }
    const uploaded = original.segments[index] as TranscriptSegment;
    if (meaningOf(segment) === meaningOf(uploaded) && englishOf(uploaded) !== "") {
      return withEnglishText(segment, englishOf(uploaded));
    }
    sentences.push(index);
    return segment;
  });
  const settled = segments.some((segment, index) => segment !== edited.segments[index]);
  return { document: settled ? { ...edited, segments } : edited, sentences };
}

/** `document` with new English for the given sentences. */
export function withTranslations(
  document: Transcript,
  english: ReadonlyMap<number, string>,
): Transcript {
  return {
    ...document,
    segments: document.segments.map((segment, index) => {
      const text = english.get(index);
      return text === undefined ? segment : withEnglishText(segment, text);
    }),
  };
}

/**
 * Problems with `edited` as a correction of `original` (empty when acceptable). Assumes both
 * already pass `validateTranscript`; this adds the editing rules from the module comment.
 * Sentences in `pendingEnglish` are about to be translated, so their English may still be empty.
 */
export function editProblems(
  original: Transcript,
  edited: Transcript,
  pendingEnglish: ReadonlySet<number> = new Set(),
): string[] {
  const problems: string[] = [];
  for (const key of ["schema_version", "transcript_id", "language", "duration_ms"] as const) {
    if (original[key] !== edited[key]) problems.push(`${key} must not change`);
  }
  if (
    original.transcription.backend !== edited.transcription.backend ||
    original.transcription.model !== edited.transcription.model ||
    original.transcription.model_revision !== edited.transcription.model_revision
  ) {
    problems.push("transcription must not change");
  }
  if (original.segments.length !== edited.segments.length) {
    problems.push("the number of sentences must not change");
    return problems;
  }
  edited.segments.forEach((segment, index) => {
    const before = original.segments[index] as TranscriptSegment;
    const where = `sentence ${index + 1}`;
    if (segment.start_ms !== before.start_ms || segment.end_ms !== before.end_ms) {
      problems.push(`${where}: start and end times must not change`);
    }
    for (const language of Object.keys(segment.translations)) {
      if (language !== EDIT_TRANSLATION_LANGUAGE && !(language in before.translations)) {
        problems.push(`${where}: unexpected translation '${language}'`);
      }
    }
    if (!segmentChanged(before, segment)) return;
    if (!textMatchesWords(segment)) {
      problems.push(`${where}: the text must equal its words`);
    }
    if (segment.words.some((word) => /\s/u.test(word.text))) {
      problems.push(`${where}: a word contains a space`);
    }
    if (
      !pendingEnglish.has(index) &&
      containsSpeechText(segment.text) &&
      (segment.translations[EDIT_TRANSLATION_LANGUAGE]?.text.trim() ?? "") === ""
    ) {
      problems.push(`${where}: the English translation is empty`);
    }
  });
  return problems.slice(0, 20);
}
