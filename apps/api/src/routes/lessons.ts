import { CONFIRM_DELETE_HEADER, isLessonId } from "@dls/shared";
import { Hono } from "hono";
import { type AppContext, type AppEnv, allow } from "../app.ts";
import { AppError, notFound } from "../errors.ts";
import {
  audioKey,
  findLesson,
  type LessonRow,
  lessonPrefix,
  now,
  type ProgressRow,
  toLesson,
  transcriptKey,
} from "../lessons.ts";
import { invalid, jsonBody, only, optionalText, text } from "../validation.ts";

export const lessonRoutes = new Hono<AppEnv>();

/** The lesson ID path parameter; anything but 32 hex digits is "not found". */
export function lessonId(c: AppContext): string {
  const id = c.req.param("id") ?? "";
  if (!isLessonId(id)) {
    throw notFound("Lesson");
  }
  return id;
}

type Joined = LessonRow & {
  p_position_ms: number | null;
  p_completed: number | null;
  p_client_updated_at: number | null;
  p_updated_at: string | null;
};

function split(row: Joined): [LessonRow, ProgressRow | null] {
  const { p_position_ms, p_completed, p_client_updated_at, p_updated_at, ...lesson } = row;
  const progress =
    p_position_ms === null ||
    p_completed === null ||
    p_client_updated_at === null ||
    p_updated_at === null
      ? null
      : {
          lesson_id: lesson.id,
          position_ms: p_position_ms,
          completed: p_completed,
          client_updated_at: p_client_updated_at,
          updated_at: p_updated_at,
        };
  return [lesson, progress];
}

const SELECT_JOINED = `
  SELECT l.*, p.position_ms AS p_position_ms, p.completed AS p_completed,
         p.client_updated_at AS p_client_updated_at, p.updated_at AS p_updated_at
  FROM lessons l LEFT JOIN progress p ON p.lesson_id = l.id AND p.user_id = ?`;

lessonRoutes.get("/lessons", async (c) => {
  const { subject } = allow(c, "owner");
  const status = c.req.query("status") ?? "ready";
  if (!["ready", "pending", "all"].includes(status)) {
    throw invalid("status must be ready, pending or all.");
  }
  const podcast = c.req.query("podcast");
  const limit = Math.min(Math.max(Number(c.req.query("limit") ?? 100) || 100, 1), 500);
  const offset = Math.max(Number(c.req.query("offset") ?? 0) || 0, 0);
  const conditions = [status === "all" ? "l.status != 'deleting'" : "l.status = ?"];
  const params: (string | number)[] = [subject];
  if (status !== "all") params.push(status);
  if (podcast !== undefined) {
    conditions.push("l.podcast IS ?");
    params.push(podcast);
  }
  const { results } = await c.env.DB.prepare(
    `${SELECT_JOINED} WHERE ${conditions.join(" AND ")} ORDER BY l.created_at DESC, l.id LIMIT ? OFFSET ?`,
  )
    .bind(...params, limit, offset)
    .all<Joined>();
  return c.json({ lessons: results.map((row) => toLesson(...split(row))), limit, offset });
});

lessonRoutes.get("/podcasts", async (c) => {
  allow(c, "owner");
  const { results } = await c.env.DB.prepare(
    "SELECT podcast, COUNT(*) AS lessons FROM lessons WHERE status = 'ready' GROUP BY podcast ORDER BY podcast",
  ).all<{ podcast: string | null; lessons: number }>();
  return c.json({ podcasts: results });
});

lessonRoutes.get("/lessons/:id", async (c) => {
  const { subject, role } = allow(c, "owner", "uploader");
  const id = lessonId(c);
  const row = await c.env.DB.prepare(`${SELECT_JOINED} WHERE l.id = ?`)
    .bind(role === "owner" ? subject : "", id)
    .first<Joined>();
  if (row === null) {
    throw notFound("Lesson");
  }
  return c.json(toLesson(...split(row)));
});

lessonRoutes.patch("/lessons/:id", async (c) => {
  allow(c, "owner");
  const id = lessonId(c);
  const body = await jsonBody(c.req.raw);
  only(body, ["title", "podcast", "episode"]);
  const lesson = await findLesson(c.env.DB, id);
  if (lesson === null || lesson.status === "deleting") {
    throw notFound("Lesson");
  }
  const title = "title" in body ? text(body, "title", 200) : lesson.title;
  const podcast = "podcast" in body ? optionalText(body, "podcast", 200) : lesson.podcast;
  const episode = "episode" in body ? optionalText(body, "episode", 200) : lesson.episode;
  await c.env.DB.prepare(
    "UPDATE lessons SET title = ?, podcast = ?, episode = ?, updated_at = ? WHERE id = ?",
  )
    .bind(title, podcast, episode, now(), id)
    .run();
  const updated = await findLesson(c.env.DB, id);
  return c.json(toLesson(updated as LessonRow));
});

/**
 * Deletes a lesson, its R2 objects (including corrected transcripts) and its progress. Vocabulary is kept (unlinked). Requires
 * X-Confirm-Delete: <lesson id>. Marked "deleting" first, so an interrupted deletion is
 * hidden from the library and is completed by repeating the request.
 */
lessonRoutes.delete("/lessons/:id", async (c) => {
  allow(c, "owner");
  const id = lessonId(c);
  if (c.req.header(CONFIRM_DELETE_HEADER) !== id) {
    throw new AppError(
      "invalid_request",
      `Deletion must be confirmed with the ${CONFIRM_DELETE_HEADER} header set to the lesson ID.`,
    );
  }
  const lesson = await findLesson(c.env.DB, id);
  if (lesson === null) {
    throw notFound("Lesson");
  }
  await c.env.DB.prepare("UPDATE lessons SET status = 'deleting', updated_at = ? WHERE id = ?")
    .bind(now(), id)
    .run();
  // Audio, the uploaded transcript and any corrected versions (also ones orphaned by an
  // interrupted save) share the lesson's prefix.
  const keys = new Set([audioKey(id), transcriptKey(id)]);
  let cursor: string | undefined;
  do {
    const page = await c.env.MEDIA.list({
      prefix: lessonPrefix(id),
      ...(cursor ? { cursor } : {}),
    });
    for (const object of page.objects) keys.add(object.key);
    cursor = page.truncated ? page.cursor : undefined;
  } while (cursor !== undefined);
  await c.env.MEDIA.delete([...keys]);
  await c.env.DB.batch([
    c.env.DB.prepare(
      "UPDATE vocabulary SET lesson_id = NULL, segment_id = NULL WHERE lesson_id = ?",
    ).bind(id),
    c.env.DB.prepare("DELETE FROM progress WHERE lesson_id = ?").bind(id),
    c.env.DB.prepare("DELETE FROM lessons WHERE id = ?").bind(id),
  ]);
  return c.body(null, 204);
});
