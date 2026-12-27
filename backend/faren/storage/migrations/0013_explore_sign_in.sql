-- Saved sign-ins (header name -> secret name) that an exploration sends with its page requests.
-- Strictly additive: existing sessions start with NULL (no sign-in).

ALTER TABLE explore_sessions ADD COLUMN secret_header_refs_json TEXT NULL;
