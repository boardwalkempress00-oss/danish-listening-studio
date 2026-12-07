/** API contract v1 shared by the Worker, the uploader and the web app. */
import type { Transcript } from "./transcript.ts";

export const API_PREFIX = "/api/v1";
/** Required on every state-changing request (CSRF defence: forces a CORS preflight). */
export const CLIENT_HEADER = "X-DLS-Client";
/** Required on lesson deletion; must equal the lesson ID. */
export const CONFIRM_DELETE_HEADER = "X-Confirm-Delete";
export const REQUEST_ID_HEADER = "X-Request-Id";
export const PROFILE_FINGERPRINT_PATTERN = /^[0-9a-f]{16}$/;

export const AUDIO_CONTENT_TYPES = [
  "audio/mpeg",
  "audio/mp4",
  "audio/aac",
  "audio/wav",
  "audio/flac",
] as const;
export type AudioContentType = (typeof AUDIO_CONTENT_TYPES)[number];

export type ErrorCode =
  | "unauthenticated"
  | "forbidden"
  | "not_found"
  | "method_not_allowed"
  | "invalid_request"
  | "conflict"
  | "gone"
  | "length_required"
  | "payload_too_large"
  | "unsupported_media_type"
  | "range_not_satisfiable"
  | "integrity_mismatch"
  | "translation_incomplete"
  | "translation_unavailable"
  | "translation_limit_exceeded"
  | "lesson_incomplete"
  | "quota_exceeded"
  | "precondition_failed"
  | "precondition_required"
  | "internal_error";

/** Response of saving a transcript correction. */
export interface EditResult {
  lesson: Lesson;
  /** The saved transcript, including any English translated automatically. */
  transcript: Transcript;
  /** How many sentences got machine-translated English. */
  translated: number;
}

export interface ErrorResponse {
  error: { code: ErrorCode; message: string; request_id: string; details?: string[] };
}

export type LessonStatus = "pending" | "ready" | "deleting";

export interface LessonRegistration {
  transcript_id: string;
  title: string;
  podcast: string | null;
  episode: string | null;
  profile_fingerprint: string;
  audio: {
    sha256: string;
    size_bytes: number;
    content_type: AudioContentType;
    duration_ms: number;
  };
  transcript: { sha256: string; size_bytes: number };
}

export interface Lesson {
  id: string;
  transcript_id: string;
  title: string;
  podcast: string | null;
  episode: string | null;
  status: LessonStatus;
  duration_ms: number;
  segment_count: number | null;
  profile_fingerprint: string;
  audio: { sha256: string; size_bytes: number; content_type: string; uploaded: boolean };
  /**
   * The transcript the app serves: the owner's corrected version when `edited`, otherwise the
   * uploaded one. `sha256` is its ETag and the version `If-Match` must name when editing.
   */
  transcript: {
    sha256: string;
    size_bytes: number;
    uploaded: boolean;
    edited: boolean;
    edited_at: string | null;
  };
  created_at: string;
  updated_at: string;
  progress: Progress | null;
}

export interface LessonUpdate {
  title?: string;
  podcast?: string | null;
  episode?: string | null;
}

export interface Progress {
  lesson_id: string;
  position_ms: number;
  completed: boolean;
  /** Client clock, epoch milliseconds; the latest write wins. */
  client_updated_at: number;
  updated_at: string;
}

export interface ProgressUpdate {
  position_ms: number;
  completed: boolean;
  client_updated_at: number;
}

export interface VocabularyEntry {
  id: string;
  danish: string;
  english: string | null;
  note: string | null;
  lesson_id: string | null;
  segment_id: number | null;
  /** The Danish sentence (segment text) the word was saved from. */
  context_da: string | null;
  /** The machine translation of that sentence, shown with it. */
  context_en: string | null;
  client_updated_at: number;
  created_at: string;
  updated_at: string;
}

/** `english` is the learner's own meaning or definition; the context fields are optional. */
export type VocabularyUpdate = Pick<
  VocabularyEntry,
  "danish" | "english" | "note" | "lesson_id" | "segment_id" | "client_updated_at"
> &
  Partial<Pick<VocabularyEntry, "context_da" | "context_en">>;

/** The authenticated identity (`GET /me`). */
export interface Me {
  role: "owner" | "uploader" | "monitor";
  /** The owner's email; null for service tokens (uploader, monitor). */
  email: string | null;
  /** First 16 hex digits of SHA-256(subject): a stable key to namespace per-user offline data. */
  user_key: string;
  environment: string;
  /** True only for local development authentication (never in deployed environments). */
  dev_auth: boolean;
}

export interface Health {
  status: "ok" | "degraded";
  environment: string;
  version: string;
  checks: { database: boolean; storage: boolean };
}

export interface Usage {
  stored_bytes: number;
  quota_bytes: number;
  lessons: number;
}
