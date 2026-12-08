-- v3 additionally fences scope/source-wide archive state in retrieval.
CREATE TABLE knowledge_source_events (
    seq INTEGER PRIMARY KEY, tenant TEXT NOT NULL, project TEXT NOT NULL,
    source_kind TEXT NOT NULL CHECK(source_kind IN ('legacy','import')),
    source TEXT NOT NULL, revision INTEGER NOT NULL, action TEXT NOT NULL CHECK(action IN ('archive','restore','reindex')),
    subject TEXT NOT NULL,happened INTEGER NOT NULL,request_key TEXT NOT NULL,request_digest TEXT NOT NULL,
    result TEXT NOT NULL, UNIQUE(tenant,project,source_kind,source,revision), UNIQUE(tenant,project,subject,request_key)
) STRICT;
CREATE TRIGGER knowledge_source_event_update BEFORE UPDATE ON knowledge_source_events
BEGIN SELECT RAISE(ABORT,'immutable source history'); END;
CREATE TRIGGER knowledge_source_event_delete BEFORE DELETE ON knowledge_source_events
BEGIN SELECT RAISE(ABORT,'retain source history'); END;
CREATE TRIGGER knowledge_source_event_replace BEFORE INSERT ON knowledge_source_events
WHEN EXISTS (SELECT 1 FROM knowledge_source_events WHERE seq=NEW.seq OR (tenant=NEW.tenant AND project=NEW.project AND
    (subject=NEW.subject AND request_key=NEW.request_key OR source_kind=NEW.source_kind AND source=NEW.source AND revision=NEW.revision)))
BEGIN SELECT RAISE(ABORT,'existing source history'); END;
CREATE TABLE knowledge_refresh_roots (
    job TEXT PRIMARY KEY NOT NULL REFERENCES knowledge_import_jobs(job), source_kind TEXT NOT NULL,
    source TEXT NOT NULL, predecessor_ref TEXT NOT NULL
) STRICT;
CREATE VIEW knowledge_source_catalog AS
SELECT s.tenant,s.project,s.source_ref,s.observed_from,s.observed_through,
    coalesce(v.source_kind,CASE WHEN j.job IS NULL THEN 'legacy' ELSE 'import' END) AS source_kind,
    coalesce(j.source,s.source_ref) AS source
FROM knowledge_sources s LEFT JOIN knowledge_import_jobs j ON j.tenant=s.tenant AND j.project=s.project
    AND j.state='indexed' AND s.source_ref='import/' || j.job
LEFT JOIN knowledge_refresh_roots v ON v.job=j.job;
CREATE VIEW knowledge_served_windows AS
SELECT s.* FROM knowledge_source_catalog s WHERE coalesce((
    SELECT e.action FROM knowledge_source_events e WHERE e.tenant=s.tenant AND e.project=s.project
    AND e.source_kind=s.source_kind AND e.source=s.source AND e.action IN ('archive','restore')
    ORDER BY e.revision DESC LIMIT 1),'restore')!='archive' AND NOT EXISTS (
    SELECT 1 FROM knowledge_unreviewed_classifications c WHERE c.tenant=s.tenant AND c.project=s.project AND c.source_ref=s.source_ref);
CREATE TABLE knowledge_reindex_jobs (
    job TEXT PRIMARY KEY NOT NULL, tenant TEXT NOT NULL, project TEXT NOT NULL, source_ref TEXT NOT NULL,
    subject TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('queued','building','indexed','cancelled')),
    revision INTEGER NOT NULL, policy_digest TEXT NOT NULL, base_revision INTEGER NOT NULL,
    base_digest TEXT NOT NULL, base_generation INTEGER NOT NULL, result TEXT
) STRICT;
CREATE TABLE knowledge_reindex_windows (
    job TEXT NOT NULL REFERENCES knowledge_reindex_jobs(job), source_ref TEXT NOT NULL,
    observed_from INTEGER NOT NULL,observed_through INTEGER NOT NULL,PRIMARY KEY(job,source_ref)
) STRICT;
CREATE TABLE knowledge_reindex_events (
    seq INTEGER PRIMARY KEY, job TEXT NOT NULL REFERENCES knowledge_reindex_jobs(job), revision INTEGER NOT NULL,
    subject TEXT NOT NULL, operation TEXT NOT NULL, at INTEGER NOT NULL, request_digest TEXT NOT NULL,request_key TEXT NOT NULL,
    UNIQUE(job,revision)
) STRICT;
CREATE TRIGGER knowledge_reindex_receipt_update BEFORE UPDATE ON knowledge_reindex_events
BEGIN SELECT RAISE(ABORT,'immutable index job receipt'); END;
CREATE TRIGGER knowledge_reindex_receipt_delete BEFORE DELETE ON knowledge_reindex_events
BEGIN SELECT RAISE(ABORT,'retain index job receipt'); END;

CREATE TRIGGER knowledge_reindex_receipt_replace BEFORE INSERT ON knowledge_reindex_events
WHEN EXISTS (SELECT 1 FROM knowledge_reindex_events WHERE seq=NEW.seq
    OR job=NEW.job AND revision=NEW.revision)
BEGIN SELECT RAISE(ABORT,'existing index job receipt'); END;

CREATE TABLE knowledge_refresh_sources (
    job TEXT NOT NULL REFERENCES knowledge_import_jobs(job), source_ref TEXT NOT NULL,
    PRIMARY KEY(job,source_ref)
) STRICT;

-- These entries are reserved for the destructive owner after committed and
-- verified erasure. Staged refresh, reindex, archive and unpublication produce
-- no purge receipt. Recall can only mark citations against such a receipt.
CREATE TABLE knowledge_purge_receipts (
    tenant TEXT NOT NULL,project TEXT NOT NULL,purge_id TEXT NOT NULL,source_kind TEXT NOT NULL,
    source TEXT NOT NULL,prior_revision INTEGER NOT NULL,prior_digest TEXT NOT NULL,
    checkpoint_revision INTEGER NOT NULL,checkpoint_digest TEXT NOT NULL,generation INTEGER NOT NULL,
    committed_at INTEGER NOT NULL,PRIMARY KEY(tenant,project,purge_id)
) STRICT;
CREATE TABLE knowledge_purge_members (
    tenant TEXT NOT NULL,project TEXT NOT NULL,purge_id TEXT NOT NULL,source_ref TEXT NOT NULL,
    digest TEXT NOT NULL,exclusive INTEGER NOT NULL CHECK(exclusive IN(0,1)),
    PRIMARY KEY(tenant,project,purge_id,source_ref,digest),
    FOREIGN KEY(tenant,project,purge_id) REFERENCES knowledge_purge_receipts(tenant,project,purge_id)
) STRICT;

PRAGMA user_version=3;
