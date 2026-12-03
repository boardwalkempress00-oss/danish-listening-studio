import type { Lesson, LessonStatus, Progress } from "@dls/shared";

/** R2 keys are derived only from validated lesson IDs (32 hex digits), never from input paths. */
export const audioKey = (id: string): string => `lessons/${id}/audio`;
export const transcriptKey = (id: string): string => `lessons/${id}/transcript.json`;

export interface LessonRow {
  id: string;
  transcript_id: string;
  title: string;
  podcast: string | null;
  episode: string | null;
  status: LessonStatus;
  profile_fingerprint: string;
  duration_ms: number;
  segment_count: number | null;
  audio_sha256: string;
  audio_size: number;
  audio_content_type: string;
  audio_uploaded: number;
  transcript_sha256: string;
  transcript_size: number;
  transcript_uploaded: number;
  created_at: string;
  updated_at: string;
}

export interface ProgressRow {
  lesson_id: string;
  position_ms: number;
  completed: number;
  client_updated_at: number;
  updated_at: string;
}

export const now = (): string => new Date().toISOString();

export async function findLesson(db: D1Database, id: string): Promise<LessonRow | null> {
  return db.prepare("SELECT * FROM lessons WHERE id = ?").bind(id).first<LessonRow>();
}

export function toProgress(row: ProgressRow): Progress {
  return {
    lesson_id: row.lesson_id,
    position_ms: row.position_ms,
    completed: row.completed === 1,
    client_updated_at: row.client_updated_at,
    updated_at: row.updated_at,
  };
}

export function toLesson(row: LessonRow, progress: ProgressRow | null = null): Lesson {
  return {
    id: row.id,
    transcript_id: row.transcript_id,
    title: row.title,
    podcast: row.podcast,
    episode: row.episode,
    status: row.status,
    duration_ms: row.duration_ms,
    segment_count: row.segment_count,
    profile_fingerprint: row.profile_fingerprint,
    audio: {
      sha256: row.audio_sha256,
      size_bytes: row.audio_size,
      content_type: row.audio_content_type,
      uploaded: row.audio_uploaded === 1,
    },
    transcript: {
      sha256: row.transcript_sha256,
      size_bytes: row.transcript_size,
      uploaded: row.transcript_uploaded === 1,
    },
    created_at: row.created_at,
    updated_at: row.updated_at,
    progress: progress === null ? null : toProgress(progress),
  };
}

/** Bytes reserved by every registered lesson (the storage quota counts registrations). */
export async function storedBytes(db: D1Database): Promise<{ bytes: number; lessons: number }> {
  const row = await db
    .prepare(
      "SELECT COALESCE(SUM(audio_size + transcript_size), 0) AS bytes, COUNT(*) AS lessons FROM lessons",
    )
    .first<{ bytes: number; lessons: number }>();
  return { bytes: row?.bytes ?? 0, lessons: row?.lessons ?? 0 };
}

export function hex(buffer: ArrayBuffer | undefined): string | null {
  return buffer === undefined
    ? null
    : Array.from(new Uint8Array(buffer), (byte) => byte.toString(16).padStart(2, "0")).join("");
}
