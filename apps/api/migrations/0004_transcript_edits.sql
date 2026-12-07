-- Owner corrections of a lesson's transcript. The uploaded (AI-generated) transcript stays in
-- R2 at lessons/<id>/transcript.json with its registered hash, so it can always be restored and
-- upload retries still recognise the lesson. The corrected version is a separate R2 object,
-- lessons/<id>/transcript.edited.<edited_sha256>.json; NULL columns mean "not edited".
ALTER TABLE lessons ADD COLUMN edited_sha256 TEXT;
ALTER TABLE lessons ADD COLUMN edited_size INTEGER CHECK (edited_size IS NULL OR edited_size > 0);
ALTER TABLE lessons ADD COLUMN edited_at TEXT;
