-- Install once in the knowledge policy owner's rollback-journal database.
-- Revisions double as the immutable source-edit audit and replay receipts.
CREATE TABLE knowledge_metadata_revisions (
    seq INTEGER PRIMARY KEY,
    tenant TEXT NOT NULL, project TEXT NOT NULL, source_ref TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision > 0),
    classification_revision INTEGER NOT NULL CHECK (classification_revision BETWEEN 1 AND revision),
    subject TEXT NOT NULL, happened INTEGER NOT NULL,
    request_key TEXT NOT NULL, request_digest TEXT NOT NULL,
    metadata TEXT NOT NULL,
    UNIQUE(tenant,project,source_ref,revision),
    UNIQUE(tenant,project,subject,request_key)
) STRICT;
CREATE TRIGGER knowledge_revision_update BEFORE UPDATE ON knowledge_metadata_revisions
BEGIN SELECT RAISE(ABORT, 'immutable revision'); END;
CREATE TRIGGER knowledge_revision_delete BEFORE DELETE ON knowledge_metadata_revisions
BEGIN SELECT RAISE(ABORT, 'immutable revision'); END;
CREATE TRIGGER knowledge_revision_replace BEFORE INSERT ON knowledge_metadata_revisions
WHEN EXISTS (SELECT 1 FROM knowledge_metadata_revisions WHERE seq=NEW.seq
    OR (tenant=NEW.tenant AND project=NEW.project AND (subject=NEW.subject AND request_key=NEW.request_key
    OR source_ref=NEW.source_ref AND revision=NEW.revision)))
BEGIN SELECT RAISE(ABORT, 'existing revision'); END;

-- The publisher explicitly acknowledges the revision that introduced the
-- current authority level, after reviewing that level under its own policy.
CREATE TABLE knowledge_classification_admissions (
    tenant TEXT NOT NULL, project TEXT NOT NULL, source_ref TEXT NOT NULL,
    classification_revision INTEGER NOT NULL, policy_digest TEXT NOT NULL,
    PRIMARY KEY(tenant,project,source_ref)
) STRICT;
CREATE TRIGGER knowledge_reclassify AFTER INSERT ON knowledge_metadata_revisions
WHEN NEW.revision=NEW.classification_revision
BEGIN
    DELETE FROM knowledge_sources WHERE tenant=NEW.tenant AND project=NEW.project AND source_ref=NEW.source_ref;
    DELETE FROM knowledge_classification_admissions WHERE tenant=NEW.tenant AND project=NEW.project AND source_ref=NEW.source_ref;
END;
-- Re-publication by an older publisher that only knows the v1 source window
-- must fail closed for a source whose curator declared a classification.
CREATE VIEW knowledge_unreviewed_classifications AS
SELECT r.tenant,r.project,r.source_ref
FROM knowledge_metadata_revisions r
JOIN knowledge_publications p USING(tenant,project)
WHERE r.revision=(SELECT max(h.revision) FROM knowledge_metadata_revisions h
    WHERE h.tenant=r.tenant AND h.project=r.project AND h.source_ref=r.source_ref)
AND NOT EXISTS (SELECT 1 FROM knowledge_classification_admissions a
    WHERE a.tenant=r.tenant AND a.project=r.project AND a.source_ref=r.source_ref
    AND a.classification_revision=r.classification_revision AND a.policy_digest=p.policy_digest);
CREATE TRIGGER knowledge_window_requires_review BEFORE INSERT ON knowledge_sources
WHEN EXISTS (SELECT 1 FROM knowledge_unreviewed_classifications
    WHERE tenant=NEW.tenant AND project=NEW.project AND source_ref=NEW.source_ref)
BEGIN SELECT RAISE(ABORT,'classification requires policy review'); END;
CREATE TRIGGER knowledge_window_update_requires_review BEFORE UPDATE ON knowledge_sources
WHEN EXISTS (SELECT 1 FROM knowledge_unreviewed_classifications
    WHERE tenant=NEW.tenant AND project=NEW.project AND source_ref=NEW.source_ref)
BEGIN SELECT RAISE(ABORT,'classification requires policy review'); END;
PRAGMA user_version=2;
