-- Private stopped-ledger review copy. No production reader accepts this revision.
CREATE TABLE legacy_collision_review (
    original_request TEXT PRIMARY KEY REFERENCES approval_requests(request_id),
    challenge TEXT NOT NULL UNIQUE REFERENCES challenges(challenge_id),
    source_rows_sha256 TEXT NOT NULL CHECK(length(source_rows_sha256)=64),
    successor_fingerprint TEXT NOT NULL UNIQUE CHECK(length(successor_fingerprint)=71)
) STRICT;
CREATE TRIGGER legacy_collision_review_no_update BEFORE UPDATE ON legacy_collision_review
BEGIN SELECT RAISE(ABORT, 'immutable collision plan'); END;
CREATE TRIGGER legacy_collision_review_no_delete BEFORE DELETE ON legacy_collision_review
BEGIN SELECT RAISE(ABORT, 'immutable collision plan'); END;
UPDATE meta SET value='writ-ledger-7-collision-review/1' WHERE key='schema_version';
