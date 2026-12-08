-- Apply once in the policy owner's migration transaction after source_lifecycle.sql.
CREATE TABLE knowledge_deletion_events (
  sequence INTEGER PRIMARY KEY, tenant TEXT NOT NULL,project TEXT NOT NULL,source_kind TEXT NOT NULL,source TEXT NOT NULL,
  revision INTEGER NOT NULL CHECK(revision>0), action TEXT NOT NULL CHECK(action IN ('schedule','undo')),
  subject TEXT NOT NULL, request_key TEXT NOT NULL, request_digest TEXT NOT NULL, statement TEXT NOT NULL,
  proof_id TEXT UNIQUE, happened INTEGER NOT NULL, undo_until INTEGER NOT NULL,
  review TEXT NOT NULL, result TEXT NOT NULL, UNIQUE(tenant,project,source_kind,source,revision), UNIQUE(tenant,project,subject,request_key),
  CHECK ((action='schedule')=(proof_id IS NOT NULL))
) STRICT;
CREATE TRIGGER deletion_no_update BEFORE UPDATE ON knowledge_deletion_events
BEGIN SELECT RAISE(ABORT,'immutable source deletion event'); END;
CREATE TRIGGER deletion_no_delete BEFORE DELETE ON knowledge_deletion_events
BEGIN SELECT RAISE(ABORT,'retain source deletion event'); END;
CREATE TRIGGER deletion_no_replace BEFORE INSERT ON knowledge_deletion_events WHEN EXISTS (
  SELECT 1 FROM knowledge_deletion_events WHERE sequence=NEW.sequence OR proof_id=NEW.proof_id OR
  (tenant=NEW.tenant AND project=NEW.project AND ((subject=NEW.subject AND request_key=NEW.request_key) OR
  (source_kind=NEW.source_kind AND source=NEW.source AND revision>=NEW.revision))))
BEGIN SELECT RAISE(ABORT,'source deletion conflict'); END;
DROP VIEW knowledge_served_windows;
CREATE VIEW knowledge_served_windows AS
SELECT s.* FROM knowledge_source_catalog s WHERE coalesce((
    SELECT e.action FROM knowledge_source_events e WHERE e.tenant=s.tenant AND e.project=s.project
    AND e.source_kind=s.source_kind AND e.source=s.source AND e.action IN ('archive','restore')
    ORDER BY e.revision DESC LIMIT 1),'restore')!='archive' AND NOT EXISTS (
    SELECT 1 FROM knowledge_unreviewed_classifications c WHERE c.tenant=s.tenant AND c.project=s.project AND c.source_ref=s.source_ref)
    AND coalesce((SELECT d.action FROM knowledge_deletion_events d WHERE d.tenant=s.tenant AND d.project=s.project
    AND d.source_kind=s.source_kind AND d.source=s.source ORDER BY d.revision DESC LIMIT 1),'undo')!='schedule';
PRAGMA user_version=4;
