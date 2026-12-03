import { Hono } from "hono";
import { type AppContext, type AppEnv, allow } from "../app.ts";
import { AppError, notFound } from "../errors.ts";
import { audioKey, findLesson, type LessonRow, transcriptKey } from "../lessons.ts";
import { parseRange } from "../range.ts";
import { lessonId } from "./lessons.ts";

export const mediaRoutes = new Hono<AppEnv>();

async function readyLesson(c: AppContext): Promise<LessonRow> {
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

/** Content-addressed (the lesson ID is the audio hash), so it never changes. */
const AUDIO_CACHE = "private, max-age=31536000, immutable";

/**
 * Streams the audio from R2 with single-range support (206 Partial Content), as iOS Safari
 * requires for media playback and seeking.
 */
async function serveAudio(c: AppContext, head: boolean): Promise<Response> {
  const lesson = await readyLesson(c);
  const etag = `"${lesson.audio_sha256}"`;
  const headers = new Headers({
    "Content-Type": lesson.audio_content_type,
    "Accept-Ranges": "bytes",
    ETag: etag,
    "Cache-Control": AUDIO_CACHE,
  });
  if (c.req.header("If-None-Match") === etag) {
    return new Response(null, { status: 304, headers });
  }
  const size = lesson.audio_size;
  const ifRange = c.req.header("If-Range");
  const range =
    ifRange === undefined || ifRange === etag
      ? parseRange(c.req.header("Range") ?? null, size)
      : null;
  if (range === "unsatisfiable") {
    throw new AppError("range_not_satisfiable", "The requested range is not satisfiable.", {
      headers: { "Content-Range": `bytes */${size}`, "Accept-Ranges": "bytes" },
    });
  }
  if (head) {
    headers.set("Content-Length", String(range === null ? size : range.length));
    if (range !== null) {
      headers.set(
        "Content-Range",
        `bytes ${range.offset}-${range.offset + range.length - 1}/${size}`,
      );
    }
    return new Response(null, { status: range === null ? 200 : 206, headers });
  }
  const object = await c.env.MEDIA.get(audioKey(lesson.id), range === null ? {} : { range });
  if (object === null) {
    throw new AppError("internal_error", "The audio object is missing.", {
      cause: "r2 object missing",
    });
  }
  if (range === null) {
    headers.set("Content-Length", String(size));
    return new Response(object.body, { status: 200, headers });
  }
  headers.set("Content-Length", String(range.length));
  headers.set("Content-Range", `bytes ${range.offset}-${range.offset + range.length - 1}/${size}`);
  return new Response(object.body, { status: 206, headers });
}

mediaRoutes.get("/lessons/:id/audio", (c) => serveAudio(c, false));
mediaRoutes.on("HEAD", "/lessons/:id/audio", (c) => serveAudio(c, true));

mediaRoutes.get("/lessons/:id/transcript", async (c) => {
  const lesson = await readyLesson(c);
  const etag = `"${lesson.transcript_sha256}"`;
  const headers = new Headers({
    "Content-Type": "application/json; charset=utf-8",
    ETag: etag,
    "Cache-Control": "private, no-cache",
  });
  if (c.req.header("If-None-Match") === etag) {
    return new Response(null, { status: 304, headers });
  }
  const object = await c.env.MEDIA.get(transcriptKey(lesson.id));
  if (object === null) {
    throw new AppError("internal_error", "The transcript object is missing.", {
      cause: "r2 object missing",
    });
  }
  return new Response(object.body, { status: 200, headers });
});
