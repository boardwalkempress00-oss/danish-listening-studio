-- Automatic English translation of corrected sentences (Workers AI, ADR 0012): characters sent
-- per UTC day, so a daily limit keeps the account inside the free Workers AI allocation.
CREATE TABLE translation_usage (
  day TEXT PRIMARY KEY NOT NULL CHECK (length(day) = 10),
  characters INTEGER NOT NULL CHECK (characters >= 0)
);
