-- Apply in the policy owner's migration transaction after schema v4.
CREATE TABLE knowledge_erasure_jobs (
 tenant TEXT NOT NULL,project TEXT NOT NULL,purge_id TEXT NOT NULL,source_kind TEXT NOT NULL,source TEXT NOT NULL,
 revision INTEGER NOT NULL,subject TEXT NOT NULL,decision TEXT NOT NULL,plan TEXT NOT NULL,plan_digest TEXT NOT NULL,
 completed_evidence TEXT,PRIMARY KEY(tenant,project,purge_id),UNIQUE(tenant,project,source_kind,source,revision)
) STRICT;
CREATE UNIQUE INDEX knowledge_erasure_in_progress ON knowledge_erasure_jobs(tenant,project) WHERE completed_evidence IS NULL;
CREATE TABLE knowledge_erasure_members (
 tenant TEXT NOT NULL,project TEXT NOT NULL,purge_id TEXT NOT NULL,source_ref TEXT NOT NULL,digest TEXT NOT NULL,
 exclusive INTEGER NOT NULL CHECK(exclusive IN (0,1)),PRIMARY KEY(tenant,project,purge_id,source_ref,digest),
 FOREIGN KEY(tenant,project,purge_id) REFERENCES knowledge_erasure_jobs(tenant,project,purge_id)
) STRICT;
CREATE TABLE knowledge_erasure_proofs (
 proof TEXT PRIMARY KEY NOT NULL,statement TEXT NOT NULL,tenant TEXT NOT NULL,project TEXT NOT NULL,purge_id TEXT NOT NULL,
 FOREIGN KEY(tenant,project,purge_id) REFERENCES knowledge_erasure_jobs(tenant,project,purge_id)
) STRICT;
CREATE TABLE knowledge_erasure_slots (
 tenant TEXT NOT NULL,project TEXT NOT NULL,slot TEXT NOT NULL,revision INTEGER NOT NULL,digest TEXT NOT NULL,generation INTEGER NOT NULL,
 PRIMARY KEY(tenant,project,slot)
) STRICT;
CREATE TRIGGER erasure_import_fence BEFORE INSERT ON knowledge_import_jobs WHEN EXISTS (
 SELECT 1 FROM knowledge_erasure_jobs WHERE tenant=NEW.tenant AND project=NEW.project AND completed_evidence IS NULL)
BEGIN SELECT RAISE(ABORT,'pending source erasure'); END;
CREATE TRIGGER erasure_reindex_fence BEFORE INSERT ON knowledge_reindex_jobs WHEN EXISTS (
 SELECT 1 FROM knowledge_erasure_jobs WHERE tenant=NEW.tenant AND project=NEW.project AND completed_evidence IS NULL)
BEGIN SELECT RAISE(ABORT,'pending source erasure'); END;
PRAGMA user_version=5;
