import {
  danishOf,
  EDIT_TRANSLATION_LANGUAGE,
  type EditResult,
  editProblems,
  planRetranslation,
  sha256Hex,
  type Transcript,
  type TranscriptSegment,
  untranslatedSegments,
  validateTranscript,
  withTranslations,
} from "@dls/shared";
import { Hono } from "hono";
import { type AppContext, type AppEnv, allow } from "../app.ts";
import { AppError, notFound } from "../errors.ts";
import {
  editedTranscriptKey,
  findLesson,
  type LessonRow,
  now,
  servedTranscript,
  storedBytes,
  toLesson,
  transcriptKey,
} from "../lessons.ts";
import {
  fakeTranslator,
  MAX_SENTENCES_PER_SAVE,
  reserveCharacters,
  TRANSLATION_MODEL,
  TranslationFailed,
  type Translator,
  translationLimitReached,
  translationUnavailable,
  workersAiTranslator,
} from "../translation.ts";
import { invalid } from "../validation.ts";
import { lessonId } from "./lessons.ts";

/**
 * Owner corrections of a lesson's transcript.
 *
 *   PUT    /lessons/:id/transcript/edit   save a corrected transcript (the whole document)
 *   DELETE /lessons/:id/transcript/edit   restore the uploaded (AI-generated) transcript
 *
 * Both require `If-Match: "<sha256>"` naming the version the change is based on (the
 * transcript's ETag), so a change made elsewhere in the meantime is never overwritten silently
 * (412). The uploaded transcript is never modified: corrections are stored as a separate R2
 * object named by their SHA-256, and D1 records which version is served. The swap is a single
 * conditional D1 update; objects that lose a race or are replaced are deleted afterwards.
 *
 * Sentences whose Danish was corrected while their English was left as it was get new English
 * from machine translation before anything is stored (`planRetranslation`), so a save never
 * keeps English that describes the old Danish. If translation fails, nothing is saved.
 */
export const editingRoutes = new Hono<AppEnv>();

const SHA256_ETAG = /^"([0-9a-f]{64})"$/;

async function editableLesson(c: AppContext): Promise<LessonRow> {
  allow(c, "owner");
  const lesson = await findLesson(c.env.DB, lessonId(c));
  if (lesson === null || lesson.status === "deleting") {
    throw notFound("Lesson");
  }
  if (lesson.status !== "ready") {
    throw new AppError("lesson_incomplete", "The lesson has not finished uploading.");
  }
  return lesson;
}

/** The SHA-256 named by `If-Match`, required to match the served version. */
function basedOn(c: AppContext, lesson: LessonRow): string {
  const header = c.req.header("If-Match");
  if (header === undefined) {
    throw new AppError(
      "precondition_required",
      'Name the version you edited with If-Match: "<sha256>".',
    );
  }
  const base = SHA256_ETAG.exec(header.trim())?.[1];
  if (base === undefined) {
    throw invalid('If-Match must be "<sha256>" (the transcript ETag).');
  }
  if (base !== servedTranscript(lesson).sha256) {
    throw stale();
  }
  return base;
}

const stale = () =>
  new AppError(
    "precondition_failed",
    "The transcript was changed elsewhere since you opened it. Reload it before saving again.",
  );

async function readJson(c: AppContext, key: string): Promise<unknown> {
  const object = await c.env.MEDIA.get(key);
  if (object === null) {
    throw new AppError("internal_error", "The transcript object is missing.", {
      cause: "r2 object missing",
    });
  }
  return object.json();
}

function translatorFor(c: AppContext): Translator {
  if (c.var.config.fakeTranslation) return fakeTranslator;
  if (c.env.AI === undefined) throw translationUnavailable("no AI binding");
  return workersAiTranslator(c.env.AI);
}

/** English for `danish`, within today's allowance. Throws instead of returning less. */
export async function translateWithinLimit(
  c: AppContext,
  danish: readonly string[],
): Promise<string[]> {
  const translator = translatorFor(c);
  const characters = danish.reduce((sum, text) => sum + text.length, 0);
  if (
    !(await reserveCharacters(c.env.DB, characters, c.var.config.maxTranslationCharactersPerDay))
  ) {
    throw translationLimitReached();
  }
  const started = Date.now();
  try {
    const english = await translator.translate(danish);
    if (english.length !== danish.length) throw new TranslationFailed("wrong number of results");
    console.log(
      JSON.stringify({
        ts: new Date().toISOString(),
        level: "info",
        event: "translation",
        request_id: c.var.requestId,
        sentences: danish.length,
        characters,
        duration_ms: Date.now() - started,
      }),
    );
    return english;
  } catch (error) {
    throw translationUnavailable(
      error instanceof TranslationFailed ? error.message : "translator error",
    );
  }
}

/** Points the lesson at `edited` (null: the uploaded transcript) if it still serves `base`. */
async function swap(
  c: AppContext,
  id: string,
  base: string,
  edited: { sha256: string; size: number } | null,
): Promise<boolean> {
  const result = await c.env.DB.prepare(
    `UPDATE lessons SET edited_sha256 = ?, edited_size = ?, edited_at = ?, updated_at = ?
     WHERE id = ? AND status = 'ready' AND COALESCE(edited_sha256, transcript_sha256) = ?`,
  )
    .bind(
      edited?.sha256 ?? null,
      edited?.size ?? null,
      edited === null ? null : now(),
      now(),
      id,
      base,
    )
    .run();
  return result.meta.changes === 1;
}

/** Deletes a corrected version's object unless the lesson (still) serves it. */
async function discard(c: AppContext, id: string, sha256: string | null): Promise<void> {
  if (sha256 === null) return;
  const current = await findLesson(c.env.DB, id);
  if (current?.edited_sha256 !== sha256) {
    await c.env.MEDIA.delete(editedTranscriptKey(id, sha256));
  }
}

editingRoutes.put("/lessons/:id/transcript/edit", async (c) => {
  const lesson = await editableLesson(c);
  const base = basedOn(c, lesson);
  const type = (c.req.header("Content-Type") ?? "").split(";")[0]?.trim().toLowerCase();
  if (type !== "application/json") {
    throw new AppError("unsupported_media_type", "Content-Type must be application/json.");
  }
  const received = new Uint8Array(await c.req.arrayBuffer());
  if (received.length > c.var.config.maxTranscriptBytes) {
    throw new AppError(
      "payload_too_large",
      `Transcript exceeds ${c.var.config.maxTranscriptBytes} bytes.`,
    );
  }
  let data: unknown;
  try {
    data = JSON.parse(new TextDecoder("utf-8", { fatal: true, ignoreBOM: false }).decode(received));
  } catch {
    throw invalid("The transcript is not valid UTF-8 JSON.");
  }
  const result = validateTranscript(data);
  if (!result.ok) {
    throw new AppError("invalid_request", "The transcript violates the transcript contract.", {
      status: 422,
      details: result.errors,
    });
  }
  // The uploaded transcript passed the full contract at ingestion and is never modified.
  const original = (await readJson(c, transcriptKey(lesson.id))) as Transcript;
  const served =
    lesson.edited_sha256 === null
      ? original
      : ((await readJson(c, editedTranscriptKey(lesson.id, lesson.edited_sha256))) as Transcript);
  const plan = planRetranslation(original, served, result.value);
  const problems = editProblems(original, plan.document, new Set(plan.sentences));
  if (problems.length > 0) {
    throw new AppError("invalid_request", "The correction is not allowed.", {
      status: 422,
      details: problems,
    });
  }
  if (plan.sentences.length > MAX_SENTENCES_PER_SAVE) {
    throw new AppError(
      "invalid_request",
      `At most ${MAX_SENTENCES_PER_SAVE} sentences can be translated per save; save your corrections in parts.`,
      { status: 422 },
    );
  }
  let edited: Transcript = result.value;
  let bytes: Uint8Array<ArrayBuffer> = received;
  if (plan.document !== result.value || plan.sentences.length > 0) {
    const english =
      plan.sentences.length === 0
        ? []
        : await translateWithinLimit(
            c,
            plan.sentences.map((index) =>
              danishOf(plan.document.segments[index] as TranscriptSegment),
            ),
          );
    edited = withTranslations(
      plan.document,
      new Map(plan.sentences.map((index, k) => [index, english[k] as string])),
    );
    // The final document must pass the full contract and editing rules on its own.
    const final = validateTranscript(edited);
    const remaining = final.ok ? editProblems(original, edited) : final.errors;
    if (remaining.length > 0) {
      throw translationUnavailable("translated document invalid");
    }
    bytes = new TextEncoder().encode(JSON.stringify(edited)) as Uint8Array<ArrayBuffer>;
    if (bytes.length > c.var.config.maxTranscriptBytes) {
      throw new AppError(
        "payload_too_large",
        `Transcript exceeds ${c.var.config.maxTranscriptBytes} bytes.`,
      );
    }
  }
  const missing = untranslatedSegments(edited, EDIT_TRANSLATION_LANGUAGE);
  if (missing.length > 0) {
    throw new AppError(
      "translation_incomplete",
      `${missing.length} sentence(s) have no English translation.`,
      {
        details: missing.slice(0, 20).map((segment) => `sentence ${segment + 1}`),
      },
    );
  }
  const sha256 = await sha256Hex(bytes);
  const previous = lesson.edited_sha256;
  const respond = (row: LessonRow) => {
    const body: EditResult = {
      lesson: toLesson(row),
      transcript: edited,
      translated: plan.sentences.length,
    };
    c.header("ETag", `"${body.lesson.transcript.sha256}"`);
    return c.json(body);
  };
  if (sha256 === servedTranscript(lesson).sha256) {
    return respond(lesson);
  }
  if (sha256 === lesson.transcript_sha256) {
    // Identical to the uploaded transcript: same as restoring it.
    if (!(await swap(c, lesson.id, base, null))) throw stale();
    await discard(c, lesson.id, previous);
    return respond((await findLesson(c.env.DB, lesson.id)) as LessonRow);
  }
  const { bytes: stored } = await storedBytes(c.env.DB);
  if (stored - (lesson.edited_size ?? 0) + bytes.length > c.var.config.maxStorageBytes) {
    throw new AppError(
      "quota_exceeded",
      "The storage quota of this environment would be exceeded; delete lessons or raise MAX_STORAGE_BYTES.",
    );
  }
  const key = editedTranscriptKey(lesson.id, sha256);
  await c.env.MEDIA.put(key, bytes, { sha256, httpMetadata: { contentType: "application/json" } });
  if (!(await swap(c, lesson.id, base, { sha256, size: bytes.length }))) {
    await discard(c, lesson.id, sha256);
    throw stale();
  }
  await discard(c, lesson.id, previous);
  return respond((await findLesson(c.env.DB, lesson.id)) as LessonRow);
});

editingRoutes.delete("/lessons/:id/transcript/edit", async (c) => {
  const lesson = await editableLesson(c);
  const base = basedOn(c, lesson);
  if (lesson.edited_sha256 !== null) {
    if (!(await swap(c, lesson.id, base, null))) throw stale();
    await discard(c, lesson.id, lesson.edited_sha256);
  }
  const updated = (await findLesson(c.env.DB, lesson.id)) as LessonRow;
  c.header("ETag", `"${updated.transcript_sha256}"`);
  return c.json(toLesson(updated));
});

/** A fixed, invented sentence: release checks translate it to prove the model works. */
export const TRANSLATION_CHECK_DANISH = "Jeg drikker kaffe hver morgen.";

/**
 * Translates the fixed check sentence with the real translator (owner and monitor only; it
 * counts towards the daily allowance). Used by the release check, not by the scheduled monitor.
 */
editingRoutes.get("/translation/check", async (c) => {
  allow(c, "owner", "monitor");
  const started = Date.now();
  const [english] = await translateWithinLimit(c, [TRANSLATION_CHECK_DANISH]);
  return c.json({
    model: c.var.config.fakeTranslation ? "local stand-in" : TRANSLATION_MODEL,
    danish: TRANSLATION_CHECK_DANISH,
    english,
    duration_ms: Date.now() - started,
  });
});
