-- Start of the current run of confirmed-empty checks for a source that used to have records.
-- A streak longer than the health window moves the source to "needs attention".
-- Strictly additive: existing rows start with NULL (no streak known).

ALTER TABLE sources ADD COLUMN empty_since TEXT NULL;
