import { AppError } from "./errors.ts";

/**
 * Danish→English machine translation of corrected sentences (ADR 0012).
 *
 * The domain logic (which sentences need English) lives in @dls/shared `planRetranslation`;
 * this module is the adapter: Workers AI in deployed environments, a deterministic stand-in in
 * local development and tests. Sentence text is never logged; only counts and timings are.
 */
export interface Translator {
  /** English for each Danish sentence, in order. Rejects if any sentence fails. */
  translate(danish: readonly string[]): Promise<string[]>;
}

export const TRANSLATION_MODEL = "@cf/meta/m2m100-1.2b";

/** At most this many sentences per save: keeps a save within the Workers subrequest limit. */
export const MAX_SENTENCES_PER_SAVE = 25;
const CONCURRENCY = 5;
/** Longer output than this is treated as a model failure (runaway generation). */
const maxEnglishLength = (danish: string) => 4 * danish.length + 200;

export class TranslationFailed extends Error {}

function checked(danish: string, english: unknown): string {
  const text = typeof english === "string" ? english.trim() : "";
  // biome-ignore lint/suspicious/noControlCharactersInRegex: rejects control characters
  if (text === "" || text.length > maxEnglishLength(danish) || /[\u0000-\u001f]/u.test(text)) {
    throw new TranslationFailed("unusable model output");
  }
  return text;
}

async function inBatches(
  danish: readonly string[],
  one: (text: string) => Promise<string>,
): Promise<string[]> {
  const results: string[] = [];
  for (let start = 0; start < danish.length; start += CONCURRENCY) {
    results.push(...(await Promise.all(danish.slice(start, start + CONCURRENCY).map(one))));
  }
  return results;
}

export function workersAiTranslator(ai: Ai): Translator {
  return {
    translate: (danish) =>
      inBatches(danish, async (text) => {
        let output: unknown;
        try {
          output = await ai.run(TRANSLATION_MODEL, {
            text,
            source_lang: "da",
            target_lang: "en",
          });
        } catch (error) {
          throw new TranslationFailed(
            `workers ai: ${error instanceof Error ? error.name : "error"}`,
          );
        }
        const english =
          typeof output === "object" && output !== null && "translated_text" in output
            ? output.translated_text
            : undefined;
        return checked(text, english);
      }),
  };
}

/** Local development and end-to-end tests only: marks the Danish instead of translating it. */
export const fakeTranslator: Translator = {
  translate: async (danish) => danish.map((text) => checked(text, `[EN] ${text}`)),
};

/** Today's date in UTC (YYYY-MM-DD): the usage day. */
const today = () => new Date().toISOString().slice(0, 10);

/**
 * Reserves `characters` of today's translation allowance. Atomic: concurrent saves can never
 * exceed the limit together. Reserved characters are not returned when a translation fails.
 */
export async function reserveCharacters(
  db: D1Database,
  characters: number,
  limit: number,
): Promise<boolean> {
  if (characters > limit) return false;
  const result = await db
    .prepare(
      `INSERT INTO translation_usage (day, characters) VALUES (?1, ?2)
       ON CONFLICT (day) DO UPDATE SET characters = characters + excluded.characters
       WHERE translation_usage.characters + excluded.characters <= ?3`,
    )
    .bind(today(), characters, limit)
    .run();
  return result.meta.changes === 1;
}

export const translationUnavailable = (cause: string) =>
  new AppError(
    "translation_unavailable",
    "The English translation could not be updated, so nothing was saved. Your corrections are kept: try again, or write the English yourself.",
    { cause },
  );

export const translationLimitReached = () =>
  new AppError(
    "translation_limit_exceeded",
    "Today's automatic translation allowance is used up, so nothing was saved. Try again tomorrow, or write the English yourself.",
  );
