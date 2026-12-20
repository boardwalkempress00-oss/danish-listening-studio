import {
  AUDIO_CONTENT_TYPES,
  editProblems,
  lessonIdFor,
  PROFILE_FINGERPRINT_PATTERN,
  SHA256_PATTERN,
  sha256Hex,
  transcriptIdFor,
  untranslatedSegments,
  validateTranscript,
} from "@dls/shared";
import { Hono } from "hono";
import { type AppContext, type AppEnv, allow } from "../app.ts";
import { AppError, notFound } from "../errors.ts";
import {
  audioKey,
  editedTranscriptKey,
  findLesson,
  hex,
  type LessonRow,
  now,
  storedBytes,
  toLesson,
  transcriptKey,
} from "../lessons.ts";
import {
  integer,
  invalid,
  jsonBody,
  object,
  only,
  optionalText,
  pattern,
  text,
} from "../validation.ts";
import { lessonId } from "./lessons.ts";

/**
 * Ingestion protocol (idempotent; every step can be retried):
 *   1. PUT  /lessons/:id             register metadata and the expected object hashes
 *   2. PUT  /lessons/:id/audio       upload audio; R2 verifies its SHA-256
 *   3. PUT  /lessons/:id/transcript  upload the bilingual transcript; validated and hashed
 *   3b. PUT /lessons/:id/transcript/verified  optional: the transcript corrected before
 *       publication (ADR 0013), stored as the lesson's corrected version; the uploaded
 *       transcript stays the restorable original
 *   4. POST /lessons/:id/complete    verify the objects in R2, then mark the lesson ready
 * A lesson is listed in the library only when it is ready.
 */
export const ingestRoutes = new Hono<AppEnv>();

const TRANSLATION_LANGUAGE = "en";
const SOURCE_LANGUAGE = "da";
const MAX_DURATION_MS = 24 * 3_600_000;

interface Registration {
  transcript_id: string;
  title: string;
  podcast: string | null;
  episode: string | null;
  profile_fingerprint: string;
  audio_sha256: string;
  audio_size: number;
  audio_content_type: string;
  duration_ms: number;
  transcript_sha256: string;
  transcript_size: number;
}

async function parseRegistration(c: AppContext, id: string): Promise<Registration> {
  const body = await jsonBody(c.req.raw);
  only(body, [
    "transcript_id",
    "title",
    "podcast",
    "episode",
    "profile_fingerprint",
    "audio",
    "transcript",
  ]);
  const audio = object(body, "audio");
  only(audio, ["sha256", "size_bytes", "content_type", "duration_ms"], "audio");
  const transcript = object(body, "transcript");
  only(transcript, ["sha256", "size_bytes"], "transcript");
  const { maxAudioBytes, maxTranscriptBytes } = c.var.config;
  const contentType = text(audio, "content_type", 40);
  if (!(AUDIO_CONTENT_TYPES as readonly string[]).includes(contentType)) {
    throw new AppError("unsupported_media_type", "Unsupported audio content type.");
  }
  const audioSize = integer(audio, "size_bytes", 1, Number.MAX_SAFE_INTEGER);
  if (audioSize > maxAudioBytes) {
    throw new AppError("payload_too_large", `Audio exceeds ${maxAudioBytes} bytes.`);
  }
  const transcriptSize = integer(transcript, "size_bytes", 1, Number.MAX_SAFE_INTEGER);
  if (transcriptSize > maxTranscriptBytes) {
    throw new AppError("payload_too_large", `Transcript exceeds ${maxTranscriptBytes} bytes.`);
  }
  const registration: Registration = {
    transcript_id: text(body, "transcript_id", 36),
    title: text(body, "title", 200),
    podcast: optionalText(body, "podcast", 200),
    episode: optionalText(body, "episode", 200),
    profile_fingerprint: pattern(body, "profile_fingerprint", PROFILE_FINGERPRINT_PATTERN),
    audio_sha256: pattern(audio, "sha256", SHA256_PATTERN),
    audio_size: audioSize,
    audio_content_type: contentType,
    duration_ms: integer(audio, "duration_ms", 1, MAX_DURATION_MS),
    transcript_sha256: pattern(transcript, "sha256", SHA256_PATTERN),
    transcript_size: transcriptSize,
  };
  if (lessonIdFor(registration.audio_sha256) !== id) {
    throw new AppError("integrity_mismatch", "The lesson ID does not match the audio SHA-256.");
  }
  if ((await transcriptIdFor(registration.audio_sha256)) !== registration.transcript_id) {
    throw new AppError("integrity_mismatch", "The transcript ID does not match the audio.");
  }
  return registration;
}

function sameAudio(row: LessonRow, r: Registration): boolean {
  return (
    row.audio_sha256 === r.audio_sha256 &&
    row.audio_size === r.audio_size &&
    row.audio_content_type === r.audio_content_type &&
    row.transcript_id === r.transcript_id
  );
}

function sameTranscript(row: LessonRow, r: Registration): boolean {
  return (
    row.transcript_sha256 === r.transcript_sha256 &&
    row.transcript_size === r.transcript_size &&
    row.profile_fingerprint === r.profile_fingerprint
  );
}

async function checkQuota(c: AppContext, extraBytes: number): Promise<void> {
  const { bytes } = await storedBytes(c.env.DB);
  if (bytes + extraBytes > c.var.config.maxStorageBytes) {
    throw new AppError(
      "quota_exceeded",
      "The storage quota of this environment would be exceeded; delete lessons or raise MAX_STORAGE_BYTES.",
    );
  }
}

ingestRoutes.put("/lessons/:id", async (c) => {
  allow(c, "owner", "uploader");
  const id = lessonId(c);
  const r = await parseRegistration(c, id);
  const existing = await findLesson(c.env.DB, id);
  if (existing !== null) {
    if (existing.status === "deleting") {
      throw new AppError("conflict", "The lesson is being deleted; repeat the deletion first.");
    }
    if (!sameAudio(existing, r)) {
      throw new AppError(
        "conflict",
        "A lesson with this ID is registered with other audio metadata.",
      );
    }
    if (sameTranscript(existing, r)) {
      return c.json(toLesson(existing), 200);
    }
    if (existing.status === "ready") {
      throw new AppError(
        "conflict",
        "A ready lesson cannot be re-registered with another transcript; delete it first.",
      );
    }
    await checkQuota(c, r.transcript_size - existing.transcript_size);
    await c.env.DB.prepare(
      `UPDATE lessons SET transcript_sha256 = ?, transcript_size = ?, profile_fingerprint = ?,
         transcript_uploaded = 0, segment_count = NULL, edited_sha256 = NULL, edited_size = NULL,
         edited_at = NULL, updated_at = ?
       WHERE id = ? AND status = 'pending'`,
    )
      .bind(r.transcript_sha256, r.transcript_size, r.profile_fingerprint, now(), id)
      .run();
    // A verified correction belongs to the old transcript.
    if (existing.edited_sha256 !== null) {
      await c.env.MEDIA.delete(editedTranscriptKey(id, existing.edited_sha256));
    }
    return c.json(toLesson((await findLesson(c.env.DB, id)) as LessonRow), 200);
  }
  await checkQuota(c, r.audio_size + r.transcript_size);
  const timestamp = now();
  const inserted = await c.env.DB.prepare(
    `INSERT INTO lessons (id, transcript_id, title, podcast, episode, status, profile_fingerprint,
       duration_ms, audio_sha256, audio_size, audio_content_type, transcript_sha256,
       transcript_size, created_at, updated_at)
     VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?, ?, ?)
     ON CONFLICT (id) DO NOTHING`,
  )
    .bind(
      id,
      r.transcript_id,
      r.title,
      r.podcast,
      r.episode,
      r.profile_fingerprint,
      r.duration_ms,
      r.audio_sha256,
      r.audio_size,
      r.audio_content_type,
      r.transcript_sha256,
      r.transcript_size,
      timestamp,
      timestamp,
    )
    .run();
  const row = (await findLesson(c.env.DB, id)) as LessonRow;
  if (inserted.meta.changes === 0 && !(sameAudio(row, r) && sameTranscript(row, r))) {
    throw new AppError("conflict", "The lesson was registered concurrently with other content.");
  }
  return c.json(toLesson(row), inserted.meta.changes === 0 ? 200 : 201);
});

/** Lesson that is still accepting uploads, with the request size checked against it. */
async function uploadTarget(
  c: AppContext,
  expected: (row: LessonRow) => { type: string; size: number },
): Promise<LessonRow> {
  const id = lessonId(c);
  const lesson = await findLesson(c.env.DB, id);
  if (lesson === null) {
    throw notFound("Lesson");
  }
  if (lesson.status === "deleting") {
    throw new AppError("conflict", "The lesson is being deleted.");
  }
  const { type: expectedType, size: expectedSize } = expected(lesson);
  const type = (c.req.header("Content-Type") ?? "").split(";")[0]?.trim().toLowerCase();
  if (type !== expectedType) {
    throw new AppError("unsupported_media_type", `Content-Type must be ${expectedType}.`);
  }
  const length = c.req.header("Content-Length");
  if (length === undefined || !/^\d+$/.test(length)) {
    throw new AppError("length_required", "Content-Length is required.");
  }
  if (Number(length) !== expectedSize) {
    throw new AppError("integrity_mismatch", "The upload size does not match the registration.");
  }
  return lesson;
}

/** Stores `body` in R2; R2 rejects the write unless its SHA-256 is `sha256`. */
async function putVerified(
  c: AppContext,
  key: string,
  body: ReadableStream | ArrayBuffer,
  sha256: string,
  contentType: string,
): Promise<void> {
  try {
    await c.env.MEDIA.put(key, body, {
      sha256,
      httpMetadata: { contentType },
    });
  } catch (error) {
    throw new AppError("integrity_mismatch", "The uploaded content does not match its SHA-256.", {
      cause: error instanceof Error ? error.message.slice(0, 200) : "r2 put failed",
    });
  }
}

async function storedMatches(
  c: AppContext,
  key: string,
  size: number,
  sha256: string,
): Promise<boolean> {
  const object = await c.env.MEDIA.head(key);
  return object !== null && object.size === size && hex(object.checksums.sha256) === sha256;
}

ingestRoutes.put("/lessons/:id/audio", async (c) => {
  allow(c, "owner", "uploader");
  const lesson = await uploadTarget(c, (row) => ({
    type: row.audio_content_type,
    size: row.audio_size,
  }));
  const key = audioKey(lesson.id);
  if (!(await storedMatches(c, key, lesson.audio_size, lesson.audio_sha256))) {
    const body = c.req.raw.body;
    if (body === null) {
      throw new AppError("invalid_request", "The upload has no body.");
    }
    await putVerified(c, key, body, lesson.audio_sha256, lesson.audio_content_type);
  } else {
    await c.req.raw.body?.cancel();
  }
  await c.env.DB.prepare(
    "UPDATE lessons SET audio_uploaded = 1, updated_at = ? WHERE id = ? AND audio_sha256 = ?",
  )
    .bind(now(), lesson.id, lesson.audio_sha256)
    .run();
  return c.json(toLesson((await findLesson(c.env.DB, lesson.id)) as LessonRow));
});

ingestRoutes.put("/lessons/:id/transcript", async (c) => {
  allow(c, "owner", "uploader");
  const lesson = await uploadTarget(c, (row) => ({
    type: "application/json",
    size: row.transcript_size,
  }));
  const bytes = new Uint8Array(await c.req.arrayBuffer());
  if (bytes.length !== lesson.transcript_size) {
    throw new AppError("integrity_mismatch", "The upload size does not match the registration.");
  }
  if ((await sha256Hex(bytes)) !== lesson.transcript_sha256) {
    throw new AppError(
      "integrity_mismatch",
      "The transcript does not match its registered SHA-256.",
    );
  }
  let data: unknown;
  try {
    data = JSON.parse(new TextDecoder("utf-8", { fatal: true, ignoreBOM: false }).decode(bytes));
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
  const doc = result.value;
  if (doc.transcript_id !== lesson.transcript_id || doc.language !== SOURCE_LANGUAGE) {
    throw new AppError("integrity_mismatch", "The transcript does not belong to this lesson.");
  }
  const missing = untranslatedSegments(doc, TRANSLATION_LANGUAGE);
  if (missing.length > 0) {
    throw new AppError(
      "translation_incomplete",
      `${missing.length} speech segment(s) have no English translation.`,
      { details: missing.slice(0, 20).map((segment) => `segment ${segment}`) },
    );
  }
  await putVerified(
    c,
    transcriptKey(lesson.id),
    bytes.buffer,
    lesson.transcript_sha256,
    "application/json",
  );
  await c.env.DB.prepare(
    `UPDATE lessons SET transcript_uploaded = 1, segment_count = ?, updated_at = ?
     WHERE id = ? AND transcript_sha256 = ?`,
  )
    .bind(doc.segments.length, now(), lesson.id, lesson.transcript_sha256)
    .run();
  return c.json(toLesson((await findLesson(c.env.DB, lesson.id)) as LessonRow));
});

/**
 * The transcript corrected against the official text before publication (ADR 0013). Only
 * while the lesson is still pending, so a published lesson and the owner's corrections are
 * never changed by an upload. Checked with the same rules as an owner correction (timestamps
 * kept, complete English); never machine-translated here.
 */
ingestRoutes.put("/lessons/:id/transcript/verified", async (c) => {
  allow(c, "owner", "uploader");
  const id = lessonId(c);
  const lesson = await findLesson(c.env.DB, id);
  if (lesson === null) {
    throw notFound("Lesson");
  }
  if (lesson.status !== "pending") {
    throw new AppError(
      "conflict",
      "The lesson is already published; correct it in the transcript editor instead.",
    );
  }
  if (lesson.transcript_uploaded !== 1) {
    throw new AppError("lesson_incomplete", "Upload the transcript before its verified version.");
  }
  const type = (c.req.header("Content-Type") ?? "").split(";")[0]?.trim().toLowerCase();
  if (type !== "application/json") {
    throw new AppError("unsupported_media_type", "Content-Type must be application/json.");
  }
  const bytes = new Uint8Array(await c.req.arrayBuffer());
  if (bytes.length > c.var.config.maxTranscriptBytes) {
    throw new AppError(
      "payload_too_large",
      `Transcript exceeds ${c.var.config.maxTranscriptBytes} bytes.`,
    );
  }
  let data: unknown;
  try {
    data = JSON.parse(new TextDecoder("utf-8", { fatal: true, ignoreBOM: false }).decode(bytes));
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
  const doc = result.value;
  if (doc.transcript_id !== lesson.transcript_id || doc.language !== SOURCE_LANGUAGE) {
    throw new AppError("integrity_mismatch", "The transcript does not belong to this lesson.");
  }
  const missing = untranslatedSegments(doc, TRANSLATION_LANGUAGE);
  if (missing.length > 0) {
    throw new AppError(
      "translation_incomplete",
      `${missing.length} speech segment(s) have no English translation.`,
      { details: missing.slice(0, 20).map((segment) => `segment ${segment}`) },
    );
  }
  const stored = await c.env.MEDIA.get(transcriptKey(id));
  if (stored === null) {
    throw new AppError("lesson_incomplete", "Upload the transcript before its verified version.");
  }
  const problems = editProblems((await stored.json()) as typeof doc, doc);
  if (problems.length > 0) {
    throw new AppError("invalid_request", "The correction is not allowed.", {
      status: 422,
      details: problems,
    });
  }
  const sha256 = await sha256Hex(bytes);
  const edited = sha256 === lesson.transcript_sha256 ? null : sha256;
  if (edited !== null && edited !== lesson.edited_sha256) {
    await checkQuota(c, bytes.length - (lesson.edited_size ?? 0));
    await putVerified(c, editedTranscriptKey(id, edited), bytes.buffer, edited, "application/json");
  }
  const updated = await c.env.DB.prepare(
    `UPDATE lessons SET edited_sha256 = ?, edited_size = ?, edited_at = ?, updated_at = ?
     WHERE id = ? AND status = 'pending' AND transcript_sha256 = ?`,
  )
    .bind(
      edited,
      edited === null ? null : bytes.length,
      edited === null ? null : now(),
      now(),
      id,
      lesson.transcript_sha256,
    )
    .run();
  if (updated.meta.changes !== 1) {
    // Published or re-registered meanwhile: keep nothing of this request.
    if (edited !== null && edited !== lesson.edited_sha256) {
      await c.env.MEDIA.delete(editedTranscriptKey(id, edited));
    }
    throw new AppError("conflict", "The lesson changed while its verified version was uploaded.");
  }
  if (lesson.edited_sha256 !== null && lesson.edited_sha256 !== edited) {
    await c.env.MEDIA.delete(editedTranscriptKey(id, lesson.edited_sha256));
  }
  return c.json(toLesson((await findLesson(c.env.DB, id)) as LessonRow));
});

ingestRoutes.post("/lessons/:id/complete", async (c) => {
  allow(c, "owner", "uploader");
  const id = lessonId(c);
  const lesson = await findLesson(c.env.DB, id);
  if (lesson === null) {
    throw notFound("Lesson");
  }
  if (lesson.status === "ready") {
    return c.json(toLesson(lesson));
  }
  if (lesson.status === "deleting") {
    throw new AppError("conflict", "The lesson is being deleted.");
  }
  const audio = await storedMatches(c, audioKey(id), lesson.audio_size, lesson.audio_sha256);
  const transcript =
    lesson.transcript_uploaded === 1 &&
    (await storedMatches(c, transcriptKey(id), lesson.transcript_size, lesson.transcript_sha256));
  const verified =
    lesson.edited_sha256 === null ||
    (lesson.edited_size !== null &&
      (await storedMatches(
        c,
        editedTranscriptKey(id, lesson.edited_sha256),
        lesson.edited_size,
        lesson.edited_sha256,
      )));
  if (!verified) {
    throw new AppError("lesson_incomplete", "The lesson is missing verified uploads.", {
      details: ["verified transcript"],
    });
  }
  if (!audio || !transcript) {
    await c.env.DB.prepare(
      "UPDATE lessons SET audio_uploaded = ?, transcript_uploaded = ?, updated_at = ? WHERE id = ?",
    )
      .bind(audio ? 1 : 0, transcript ? 1 : 0, now(), id)
      .run();
    const parts = [...(audio ? [] : ["audio"]), ...(transcript ? [] : ["transcript"])];
    throw new AppError("lesson_incomplete", "The lesson is missing verified uploads.", {
      details: parts,
    });
  }
  await c.env.DB.prepare(
    "UPDATE lessons SET status = 'ready', updated_at = ? WHERE id = ? AND status = 'pending'",
  )
    .bind(now(), id)
    .run();
  return c.json(toLesson((await findLesson(c.env.DB, id)) as LessonRow));
});
