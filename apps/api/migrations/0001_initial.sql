-- Lessons: one per audio recording (id = first 32 hex digits of the audio SHA-256).
CREATE TABLE lessons (
  id TEXT PRIMARY KEY CHECK (length(id) = 32),
  transcript_id TEXT NOT NULL,
  title TEXT NOT NULL,
  podcast TEXT,
  episode TEXT,
  status TEXT NOT NULL CHECK (status IN ('pending', 'ready', 'deleting')),
  profile_fingerprint TEXT NOT NULL,
  duration_ms INTEGER NOT NULL CHECK (duration_ms > 0),
  segment_count INTEGER,
  audio_sha256 TEXT NOT NULL,
  audio_size INTEGER NOT NULL CHECK (audio_size > 0),
  audio_content_type TEXT NOT NULL,
  audio_uploaded INTEGER NOT NULL DEFAULT 0 CHECK (audio_uploaded IN (0, 1)),
  transcript_sha256 TEXT NOT NULL,
  transcript_size INTEGER NOT NULL CHECK (transcript_size > 0),
  transcript_uploaded INTEGER NOT NULL DEFAULT 0 CHECK (transcript_uploaded IN (0, 1)),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX lessons_status_created ON lessons (status, created_at);

-- Listening progress per user and lesson; the latest client write wins.
CREATE TABLE progress (
  user_id TEXT NOT NULL,
  lesson_id TEXT NOT NULL REFERENCES lessons (id) ON DELETE CASCADE,
  position_ms INTEGER NOT NULL CHECK (position_ms >= 0),
  completed INTEGER NOT NULL CHECK (completed IN (0, 1)),
  client_updated_at INTEGER NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (user_id, lesson_id)
);

-- Vocabulary entries with client-generated UUIDs (idempotent writes from offline devices).
CREATE TABLE vocabulary (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  danish TEXT NOT NULL,
  english TEXT,
  note TEXT,
  lesson_id TEXT REFERENCES lessons (id) ON DELETE SET NULL,
  segment_id INTEGER,
  client_updated_at INTEGER NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX vocabulary_user_lesson ON vocabulary (user_id, lesson_id);
