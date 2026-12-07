import type { Lesson, LessonStatus, Progress } from "@dls/shared";

/** R2 keys are derived only from validated lesson IDs (32 hex digits), never from input paths. */
export const audioKey = (id: string): string => `lessons/${id}/audio`;
export const transcriptKey = (id: string): string => `lessons/${id}/transcript.json`;
/** The owner's corrected transcript; named by its SHA-256 so a new version never overwrites it. */
export const editedTranscriptKey = (id: string, sha256: string): string =>
  `lessons/${id}/transcript.edited.${sha256}.json`;
/** Every object of a lesson (audio, transcript and any edited versions) starts with this. */
export const lessonPrefix = (id: string): string => `lessons/${id}/`;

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
  edited_sha256: string | null;
  edited_size: number | null;
  edited_at: string | null;
  created_at: string;
  updated_at: string;
}

/** The transcript the app serves: the corrected one if there is one, else the uploaded one. */
export function servedTranscript(row: LessonRow): { sha256: string; size: number; key: string } {
  return row.edited_sha256 !== null && row.edited_size !== null
    ? {
        sha256: row.edited_sha256,
        size: row.edited_size,
        key: editedTranscriptKey(row.id, row.edited_sha256),
      }
    : { sha256: row.transcript_sha256, size: row.transcript_size, key: transcriptKey(row.id) };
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
  const served = servedTranscript(row);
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
      sha256: served.sha256,
      size_bytes: served.size,
      uploaded: row.transcript_uploaded === 1,
      edited: row.edited_sha256 !== null,
      edited_at: row.edited_at,
    },
    created_at: row.created_at,
    updated_at: row.updated_at,
    progress: progress === null ? null : toProgress(progress),
  };
}

/**
 * Bytes reserved by every registered lesson (the storage quota counts registrations), including
 * corrected transcripts, which are stored next to the uploaded ones.
 */
export async function storedBytes(db: D1Database): Promise<{ bytes: number; lessons: number }> {
  const row = await db
    .prepare(
      `SELECT COALESCE(SUM(audio_size + transcript_size + COALESCE(edited_size, 0)), 0) AS bytes,
         COUNT(*) AS lessons FROM lessons`,
    )
    .first<{ bytes: number; lessons: number }>();
  return { bytes: row?.bytes ?? 0, lessons: row?.lessons ?? 0 };
}

export function hex(buffer: ArrayBuffer | undefined): string | null {
  return buffer === undefined
    ? null
    : Array.from(new Uint8Array(buffer), (byte) => byte.toString(16).padStart(2, "0")).join("");
}
