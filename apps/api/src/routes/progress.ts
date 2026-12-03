import type { Progress } from "@dls/shared";
import { Hono } from "hono";
import { type AppEnv, allow } from "../app.ts";
import { notFound } from "../errors.ts";
import { findLesson, now, type ProgressRow, toProgress } from "../lessons.ts";
import { boolean, integer, jsonBody, only } from "../validation.ts";
import { lessonId } from "./lessons.ts";

export const progressRoutes = new Hono<AppEnv>();

const MAX_TIMESTAMP = 8_640_000_000_000_000;

progressRoutes.get("/progress", async (c) => {
  const { subject } = allow(c, "owner");
  const { results } = await c.env.DB.prepare(
    "SELECT lesson_id, position_ms, completed, client_updated_at, updated_at FROM progress WHERE user_id = ? ORDER BY updated_at DESC",
  )
    .bind(subject)
    .all<ProgressRow>();
  return c.json({ progress: results.map(toProgress) });
});

progressRoutes.get("/lessons/:id/progress", async (c) => {
  const { subject } = allow(c, "owner");
  const row = await c.env.DB.prepare(
    "SELECT lesson_id, position_ms, completed, client_updated_at, updated_at FROM progress WHERE user_id = ? AND lesson_id = ?",
  )
    .bind(subject, lessonId(c))
    .first<ProgressRow>();
  if (row === null) {
    throw notFound("Progress");
  }
  return c.json(toProgress(row));
});

/**
 * Records progress from one device. Writes are idempotent and ordered by the client's
 * timestamp: an older update (for example a queued offline write) never overwrites a newer
 * one. The response carries the stored state and whether this update was applied.
 */
progressRoutes.put("/lessons/:id/progress", async (c) => {
  const { subject } = allow(c, "owner");
  const id = lessonId(c);
  const body = await jsonBody(c.req.raw);
  only(body, ["position_ms", "completed", "client_updated_at"]);
  const position = integer(body, "position_ms", 0, 24 * 3_600_000);
  const completed = boolean(body, "completed");
  const clientUpdatedAt = integer(body, "client_updated_at", 0, MAX_TIMESTAMP);
  const lesson = await findLesson(c.env.DB, id);
  if (lesson === null || lesson.status !== "ready") {
    throw notFound("Lesson");
  }
  const result = await c.env.DB.prepare(
    `INSERT INTO progress (user_id, lesson_id, position_ms, completed, client_updated_at, updated_at)
     VALUES (?, ?, ?, ?, ?, ?)
     ON CONFLICT (user_id, lesson_id) DO UPDATE SET
       position_ms = excluded.position_ms, completed = excluded.completed,
       client_updated_at = excluded.client_updated_at, updated_at = excluded.updated_at
     WHERE excluded.client_updated_at > progress.client_updated_at`,
  )
    .bind(
      subject,
      id,
      Math.min(position, lesson.duration_ms),
      completed ? 1 : 0,
      clientUpdatedAt,
      now(),
    )
    .run();
  const stored = (await c.env.DB.prepare(
    "SELECT lesson_id, position_ms, completed, client_updated_at, updated_at FROM progress WHERE user_id = ? AND lesson_id = ?",
  )
    .bind(subject, id)
    .first<ProgressRow>()) as ProgressRow;
  const progress: Progress = toProgress(stored);
  return c.json({ applied: result.meta.changes > 0, progress });
});
