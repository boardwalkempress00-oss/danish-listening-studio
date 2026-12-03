-- Vocabulary tombstones. A deleted entry ID is never recreated: a device that edited the entry
-- offline and syncs after the deletion receives 410 `gone` and drops its copy, so deleted words
-- do not reappear. IDs are random client-generated UUIDs, so a tombstone never blocks a new word.
CREATE TABLE vocabulary_deletions (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  deleted_at TEXT NOT NULL
);
