-- The knowledge owner records claim conflicts, failed indexing and source-window
-- changes. The dashboard never interprets free text as an established conflict.
CREATE TABLE knowledge_conflict_events (
    seq INTEGER PRIMARY KEY, tenant TEXT NOT NULL, project TEXT NOT NULL, conflict TEXT NOT NULL,
    revision INTEGER NOT NULL, action TEXT NOT NULL CHECK(action IN ('open','resolve')),
    left_digest TEXT NOT NULL, right_digest TEXT NOT NULL, reason TEXT NOT NULL, subject TEXT NOT NULL,
    at INTEGER NOT NULL, checkpoint_digest TEXT NOT NULL, policy_digest TEXT NOT NULL,
    request_key TEXT NOT NULL, request_digest TEXT NOT NULL,
    UNIQUE(tenant,project,conflict,revision), UNIQUE(tenant,project,subject,request_key)
) STRICT;
CREATE TRIGGER knowledge_conflict_immutable BEFORE UPDATE ON knowledge_conflict_events
BEGIN SELECT RAISE(ABORT,'immutable conflict history'); END;
CREATE TRIGGER knowledge_conflict_retain BEFORE DELETE ON knowledge_conflict_events
BEGIN SELECT RAISE(ABORT,'retain conflict history'); END;
CREATE TABLE knowledge_index_failures (
    seq INTEGER PRIMARY KEY, job TEXT NOT NULL REFERENCES knowledge_import_jobs(job),
    revision INTEGER NOT NULL, at INTEGER NOT NULL, error TEXT NOT NULL, request_digest TEXT NOT NULL,
    UNIQUE(job,revision,request_digest,error)
) STRICT;
CREATE TABLE knowledge_window_changes (
    tenant TEXT NOT NULL, project TEXT NOT NULL, revision INTEGER NOT NULL, PRIMARY KEY(tenant,project)
) STRICT;
CREATE TRIGGER knowledge_health_window_insert AFTER INSERT ON knowledge_sources BEGIN
    INSERT INTO knowledge_window_changes VALUES(NEW.tenant,NEW.project,1)
    ON CONFLICT(tenant,project) DO UPDATE SET revision=revision+1;
END;
CREATE TRIGGER knowledge_health_window_remove AFTER DELETE ON knowledge_sources BEGIN
    INSERT INTO knowledge_window_changes VALUES(OLD.tenant,OLD.project,1)
    ON CONFLICT(tenant,project) DO UPDATE SET revision=revision+1;
END;
CREATE TRIGGER knowledge_health_window_update AFTER UPDATE ON knowledge_sources BEGIN
    INSERT INTO knowledge_window_changes VALUES(OLD.tenant,OLD.project,1)
    ON CONFLICT(tenant,project) DO UPDATE SET revision=revision+1;
    INSERT INTO knowledge_window_changes VALUES(NEW.tenant,NEW.project,1)
    ON CONFLICT(tenant,project) DO UPDATE SET revision=revision+1;
END;

CREATE VIEW knowledge_open_conflicts AS
SELECT e.* FROM knowledge_conflict_events e WHERE e.action='open' AND NOT EXISTS(
    SELECT 1 FROM knowledge_conflict_events n WHERE n.tenant=e.tenant AND n.project=e.project
    AND n.conflict=e.conflict AND n.revision>e.revision);

CREATE VIEW knowledge_duplicate_chunks AS
SELECT j.tenant,j.project,c.digest,count(*) AS occurrences
FROM knowledge_import_chunks c JOIN knowledge_import_jobs j USING(job)
WHERE j.state='indexed' GROUP BY j.tenant,j.project,c.digest HAVING count(*)>1;

-- A source is stale here only when its actual immutable observation predates
-- the minimum observation time independently selected by the policy owner.
CREATE VIEW knowledge_stale_sources AS
SELECT j.tenant,j.project,j.job,j.source,j.source_version,j.started,s.observed_from
FROM knowledge_import_jobs j JOIN knowledge_sources s
    ON s.tenant=j.tenant AND s.project=j.project AND s.source_ref='import/' || j.job
WHERE j.state='indexed' AND j.started<s.observed_from;

CREATE VIEW knowledge_current_index_failures AS
SELECT j.tenant,j.project,j.job,j.source,j.source_version,f.error,f.at
FROM knowledge_import_jobs j JOIN knowledge_index_failures f USING(job)
WHERE j.state='uploading' AND f.revision=j.revision AND f.seq=(
    SELECT max(other.seq) FROM knowledge_index_failures other WHERE other.job=j.job AND other.revision=j.revision);
CREATE TRIGGER knowledge_conflict_replace BEFORE INSERT ON knowledge_conflict_events
WHEN EXISTS (SELECT 1 FROM knowledge_conflict_events WHERE seq=NEW.seq OR
    (tenant=NEW.tenant AND project=NEW.project AND (conflict=NEW.conflict AND revision=NEW.revision
    OR subject=NEW.subject AND request_key=NEW.request_key)))
BEGIN SELECT RAISE(ABORT,'existing conflict event'); END;
