import { isLessonId, type VocabularyEntry } from "@dls/shared";
import { Hono } from "hono";
import { type AppContext, type AppEnv, allow } from "../app.ts";
import { AppError, notFound } from "../errors.ts";
import { findLesson, now } from "../lessons.ts";
import {
  integer,
  invalid,
  jsonBody,
  only,
  optionalInteger,
  optionalText,
  text,
} from "../validation.ts";

export const vocabularyRoutes = new Hono<AppEnv>();

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const COLUMNS =
  "id, danish, english, note, lesson_id, segment_id, context_da, context_en, client_updated_at, created_at, updated_at";
const MAX_CONTEXT = 2000;

function entryId(c: AppContext): string {
  const id = c.req.param("id") ?? "";
  if (!UUID.test(id)) {
    throw notFound("Vocabulary entry");
  }
  return id;
}

vocabularyRoutes.get("/vocabulary", async (c) => {
  const { subject } = allow(c, "owner");
  const lesson = c.req.query("lesson_id");
  if (lesson !== undefined && !isLessonId(lesson)) {
    throw invalid("lesson_id has an invalid format.");
  }
  const statement =
    lesson === undefined
      ? c.env.DB.prepare(
          `SELECT ${COLUMNS} FROM vocabulary WHERE user_id = ? ORDER BY created_at`,
        ).bind(subject)
      : c.env.DB.prepare(
          `SELECT ${COLUMNS} FROM vocabulary WHERE user_id = ? AND lesson_id = ? ORDER BY created_at`,
        ).bind(subject, lesson);
  const { results } = await statement.all<VocabularyEntry>();
  return c.json({ vocabulary: results });
});

/** True when the entry ID was deleted; deleted IDs are never recreated (migration 0003). */
async function wasDeleted(c: AppContext, id: string): Promise<boolean> {
  const row = await c.env.DB.prepare("SELECT 1 AS gone FROM vocabulary_deletions WHERE id = ?")
    .bind(id)
    .first<{ gone: number }>();
  return row !== null;
}

/**
 * Creates or updates an entry under a client-generated UUID; the latest client write wins.
 * A deletion always wins: writing to a deleted entry answers 410 `gone`.
 */
vocabularyRoutes.put("/vocabulary/:id", async (c) => {
  const { subject } = allow(c, "owner");
  const id = entryId(c);
  const body = await jsonBody(c.req.raw);
  only(body, [
    "danish",
    "english",
    "note",
    "lesson_id",
    "segment_id",
    "context_da",
    "context_en",
    "client_updated_at",
  ]);
  const danish = text(body, "danish", 200);
  const english = optionalText(body, "english", 500);
  const note = optionalText(body, "note", 1000);
  const contextDa = optionalText(body, "context_da", MAX_CONTEXT);
  const contextEn = optionalText(body, "context_en", MAX_CONTEXT);
  const lessonId =
    body.lesson_id === null || body.lesson_id === undefined ? null : String(body.lesson_id);
  if (
    lessonId !== null &&
    (!isLessonId(lessonId) || (await findLesson(c.env.DB, lessonId)) === null)
  ) {
    throw invalid("lesson_id does not refer to a lesson.");
  }
  const segmentId = lessonId === null ? null : optionalInteger(body, "segment_id", 0, 1_000_000);
  const clientUpdatedAt = integer(body, "client_updated_at", 0, 8_640_000_000_000_000);
  if (await wasDeleted(c, id)) {
    throw new AppError("gone", "This vocabulary entry was deleted.");
  }
  const timestamp = now();
  const result = await c.env.DB.prepare(
    `INSERT INTO vocabulary (id, user_id, danish, english, note, lesson_id, segment_id,
       context_da, context_en, client_updated_at, created_at, updated_at)
     VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
     ON CONFLICT (id) DO UPDATE SET
       danish = excluded.danish, english = excluded.english, note = excluded.note,
       lesson_id = excluded.lesson_id, segment_id = excluded.segment_id,
       context_da = excluded.context_da, context_en = excluded.context_en,
       client_updated_at = excluded.client_updated_at, updated_at = excluded.updated_at
     WHERE vocabulary.user_id = excluded.user_id
       AND excluded.client_updated_at > vocabulary.client_updated_at`,
  )
    .bind(
      id,
      subject,
      danish,
      english,
      note,
      lessonId,
      segmentId,
      contextDa,
      contextEn,
      clientUpdatedAt,
      timestamp,
      timestamp,
    )
    .run();
  const entry = await c.env.DB.prepare(`SELECT ${COLUMNS}, user_id FROM vocabulary WHERE id = ?`)
    .bind(id)
    .first<VocabularyEntry & { user_id: string }>();
  if (entry === null || entry.user_id !== subject) {
    throw new AppError("conflict", "This entry ID is already in use.");
  }
  const { user_id: _owner, ...stored } = entry;
  return c.json({ applied: result.meta.changes > 0, entry: stored });
});

/** Deletes an entry and records a tombstone, atomically. Idempotent. */
vocabularyRoutes.delete("/vocabulary/:id", async (c) => {
  const { subject } = allow(c, "owner");
  const id = entryId(c);
  const owner = await c.env.DB.prepare("SELECT user_id FROM vocabulary WHERE id = ?")
    .bind(id)
    .first<{ user_id: string }>();
  if (owner !== null && owner.user_id !== subject) {
    // Another user's entry: behave as if it did not exist, and do not block that ID for them.
    return c.body(null, 204);
  }
  await c.env.DB.batch([
    c.env.DB.prepare("DELETE FROM vocabulary WHERE id = ? AND user_id = ?").bind(id, subject),
    c.env.DB.prepare(
      "INSERT OR IGNORE INTO vocabulary_deletions (id, user_id, deleted_at) VALUES (?, ?, ?)",
    ).bind(id, subject, now()),
  ]);
  return c.body(null, 204);
});
