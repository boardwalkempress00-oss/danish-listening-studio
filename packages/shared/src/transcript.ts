/**
 * Transcript data contract v1 (packages/shared/schemas/transcript.v1.schema.json).
 *
 * `validateTranscript` enforces the JSON Schema and the relational invariants that the
 * schema cannot express, exactly like the Python implementation in tools/audio-processor.
 * Parity with the canonical schema is checked by differential tests against Ajv.
 */

export const MAX_OVERLAP_MS = 50;
export const MAX_END_OVERSHOOT_MS = 500;

export interface TranscriptWord {
  text: string;
  start_ms: number;
  end_ms: number;
  probability: number | null;
}

export interface TranscriptTranslation {
  text: string;
}

export interface TranscriptSegment {
  id: number;
  start_ms: number;
  end_ms: number;
  text: string;
  words: TranscriptWord[];
  translations: Record<string, TranscriptTranslation>;
}

export interface TranscriptionInfo {
  backend: string;
  model: string;
  model_revision: string | null;
}

export interface Transcript {
  schema_version: string;
  transcript_id: string;
  language: string;
  duration_ms: number;
  transcription: TranscriptionInfo;
  segments: TranscriptSegment[];
}

export type ValidationResult<T> = { ok: true; value: T } | { ok: false; errors: string[] };

const SCHEMA_VERSION = /^1\.0\.(0|[1-9][0-9]*)$/;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const LANGUAGE = /^[a-z]{2,3}(-[A-Za-z0-9]{2,8})*$/;
const BACKEND = /^[a-z0-9][a-z0-9.-]{0,63}$/;
const MODEL = /^[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}$/;
const REVISION = /^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$/;
const SPEECH = /[\p{L}\p{N}]/u;
const MAX_ERRORS = 20;

/** Whether `text` contains speech content (a letter or digit), as in the Python processor. */
export function containsSpeechText(text: string): boolean {
  return SPEECH.test(text);
}

type Json = unknown;

function isObject(value: Json): value is Record<string, Json> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isInteger(value: Json): value is number {
  return typeof value === "number" && Number.isInteger(value);
}

function matches(value: Json, pattern: RegExp): value is string {
  return typeof value === "string" && pattern.test(value);
}

class Problems {
  readonly items: string[] = [];

  add(message: string): void {
    if (this.items.length < MAX_ERRORS) {
      this.items.push(message);
    }
  }

  /** Requires exactly `keys` (closed object, all required). Returns false if not an object. */
  shape(value: Json, keys: readonly string[], where: string): value is Record<string, Json> {
    if (!isObject(value)) {
      this.add(`${where}: must be an object`);
      return false;
    }
    for (const key of keys) {
      if (!(key in value)) {
        this.add(`${where}: missing property '${key}'`);
      }
    }
    for (const key of Object.keys(value)) {
      if (!keys.includes(key)) {
        this.add(`${where}: unknown property '${key}'`);
      }
    }
    return true;
  }
}

function checkMilliseconds(problems: Problems, value: Json, where: string): void {
  if (!isInteger(value) || value < 0) {
    problems.add(`${where}: must be an integer >= 0`);
  }
}

function checkWord(problems: Problems, word: Json, where: string): void {
  if (!problems.shape(word, ["text", "start_ms", "end_ms", "probability"], where)) {
    return;
  }
  if (typeof word.text !== "string" || word.text.length === 0) {
    problems.add(`${where}.text: must be a non-empty string`);
  }
  checkMilliseconds(problems, word.start_ms, `${where}.start_ms`);
  checkMilliseconds(problems, word.end_ms, `${where}.end_ms`);
  const probability = word.probability;
  if (
    probability !== null &&
    (typeof probability !== "number" ||
      !Number.isFinite(probability) ||
      probability < 0 ||
      probability > 1)
  ) {
    problems.add(`${where}.probability: must be a number in [0, 1] or null`);
  }
}

function checkSegment(problems: Problems, segment: Json, where: string): void {
  const keys = ["id", "start_ms", "end_ms", "text", "words", "translations"] as const;
  if (!problems.shape(segment, keys, where)) {
    return;
  }
  if (!isInteger(segment.id) || segment.id < 0) {
    problems.add(`${where}.id: must be an integer >= 0`);
  }
  checkMilliseconds(problems, segment.start_ms, `${where}.start_ms`);
  checkMilliseconds(problems, segment.end_ms, `${where}.end_ms`);
  if (typeof segment.text !== "string") {
    problems.add(`${where}.text: must be a string`);
  }
  if (Array.isArray(segment.words)) {
    segment.words.forEach((word, index) => {
      checkWord(problems, word, `${where}.words[${index}]`);
    });
  } else {
    problems.add(`${where}.words: must be an array`);
  }
  if (isObject(segment.translations)) {
    for (const [language, translation] of Object.entries(segment.translations)) {
      const here = `${where}.translations.${language}`;
      if (!LANGUAGE.test(language)) {
        problems.add(`${here}: invalid language code`);
      }
      if (problems.shape(translation, ["text"], here)) {
        if (typeof translation.text !== "string" || translation.text.length === 0) {
          problems.add(`${here}.text: must be a non-empty string`);
        }
      }
    }
  } else {
    problems.add(`${where}.translations: must be an object`);
  }
}

function checkStructure(problems: Problems, data: Json): data is Transcript {
  const keys = [
    "schema_version",
    "transcript_id",
    "language",
    "duration_ms",
    "transcription",
    "segments",
  ] as const;
  if (!problems.shape(data, keys, "document")) {
    return false;
  }
  if (!matches(data.schema_version, SCHEMA_VERSION)) {
    problems.add("schema_version: unsupported version (expected 1.0.x)");
  }
  if (!matches(data.transcript_id, UUID)) {
    problems.add("transcript_id: must be a lowercase canonical UUID");
  }
  if (!matches(data.language, LANGUAGE)) {
    problems.add("language: invalid language code");
  }
  if (!isInteger(data.duration_ms) || data.duration_ms < 1) {
    problems.add("duration_ms: must be an integer >= 1");
  }
  const info = data.transcription;
  if (problems.shape(info, ["backend", "model", "model_revision"], "transcription")) {
    if (!matches(info.backend, BACKEND)) {
      problems.add("transcription.backend: invalid backend identifier");
    }
    if (!matches(info.model, MODEL)) {
      problems.add("transcription.model: invalid model identifier");
    }
    if (info.model_revision !== null && !matches(info.model_revision, REVISION)) {
      problems.add("transcription.model_revision: invalid revision");
    }
  }
  if (Array.isArray(data.segments)) {
    data.segments.forEach((segment, index) => {
      checkSegment(problems, segment, `segments[${index}]`);
    });
  } else {
    problems.add("segments: must be an array");
  }
  return problems.items.length === 0;
}

function orderProblem(
  problems: Problems,
  previous: { start_ms: number; end_ms: number } | undefined,
  start: number,
  where: string,
): void {
  if (previous === undefined) {
    return;
  }
  if (start < previous.start_ms) {
    problems.add(`${where}: starts before the previous item`);
  } else if (previous.end_ms - start > MAX_OVERLAP_MS) {
    problems.add(`${where}: overlaps the previous item by more than ${MAX_OVERLAP_MS} ms`);
  }
}

function checkRelations(problems: Problems, doc: Transcript): void {
  const limit = doc.duration_ms + MAX_END_OVERSHOOT_MS;
  let previousSegment: TranscriptSegment | undefined;
  let previousWord: TranscriptWord | undefined;
  doc.segments.forEach((segment, position) => {
    const where = `segment ${position}`;
    if (segment.id !== position) {
      problems.add(`${where}: id ${segment.id} must equal its position ${position}`);
    }
    if (segment.end_ms < segment.start_ms) {
      problems.add(`${where}: end_ms before start_ms`);
    }
    if (segment.end_ms > limit) {
      problems.add(`${where}: ends more than ${MAX_END_OVERSHOOT_MS} ms after duration_ms`);
    }
    orderProblem(problems, previousSegment, segment.start_ms, where);
    previousSegment = segment;
    if (segment.words.length === 0 && containsSpeechText(segment.text)) {
      problems.add(`${where}: speech text without word timestamps`);
    }
    for (const language of Object.keys(segment.translations)) {
      if (language === doc.language) {
        problems.add(`${where}: translation key '${language}' equals the source language`);
      }
    }
    segment.words.forEach((word, index) => {
      const here = `${where} word ${index}`;
      if (word.end_ms < word.start_ms) {
        problems.add(`${here}: end_ms before start_ms`);
      }
      if (word.start_ms < segment.start_ms || word.end_ms > segment.end_ms) {
        problems.add(`${here}: outside its segment`);
      }
      orderProblem(problems, previousWord, word.start_ms, here);
      previousWord = word;
    });
  });
}

/** Validates `data` against the transcript contract v1 (schema plus relational invariants). */
export function validateTranscript(data: unknown): ValidationResult<Transcript> {
  const problems = new Problems();
  if (checkStructure(problems, data)) {
    checkRelations(problems, data);
  }
  return problems.items.length === 0
    ? { ok: true, value: data as Transcript }
    : { ok: false, errors: problems.items };
}

/** Speech segments of `doc` that lack a non-empty translation into `language`. */
export function untranslatedSegments(doc: Transcript, language: string): number[] {
  return doc.segments
    .filter(
      (segment) =>
        containsSpeechText(segment.text) &&
        (segment.translations[language]?.text.trim() ?? "").length === 0,
    )
    .map((segment) => segment.id);
}
