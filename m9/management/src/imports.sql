-- Additive knowledge-owner schema for resumable document and repository uploads.
CREATE TABLE knowledge_import_jobs (
    job TEXT PRIMARY KEY NOT NULL, tenant TEXT NOT NULL, project TEXT NOT NULL,
    subject TEXT NOT NULL, source TEXT NOT NULL, source_version TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('document','repository')),
    expected_files INTEGER NOT NULL, expected_bytes INTEGER NOT NULL,
    started INTEGER NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('uploading','indexed','cancelled')),
    revision INTEGER NOT NULL, base_checkpoint INTEGER, base_digest TEXT, base_generation INTEGER,
    chunk_limit INTEGER NOT NULL CHECK(chunk_limit BETWEEN 0 AND 16384),
    result TEXT
) STRICT;
CREATE UNIQUE INDEX knowledge_import_versions ON knowledge_import_jobs(tenant,project,source,source_version)
    WHERE state!='cancelled';
CREATE INDEX knowledge_import_open ON knowledge_import_jobs(tenant,project,subject) WHERE state='uploading';
CREATE TABLE knowledge_import_chunks (
    job TEXT NOT NULL REFERENCES knowledge_import_jobs(job),
    path TEXT NOT NULL, offset INTEGER NOT NULL, file_size INTEGER NOT NULL, file_digest TEXT NOT NULL,
    digest TEXT NOT NULL, byte_count INTEGER NOT NULL, payload BLOB,
    PRIMARY KEY(job,path,offset)
) STRICT;
CREATE INDEX knowledge_import_provenance ON knowledge_import_chunks(job,digest,path,offset);
CREATE TABLE knowledge_import_audit (
    seq INTEGER PRIMARY KEY, tenant TEXT NOT NULL, project TEXT NOT NULL, subject TEXT NOT NULL,
    request_key TEXT NOT NULL, request_digest TEXT NOT NULL, job TEXT NOT NULL,
    operation TEXT NOT NULL, happened INTEGER NOT NULL, receipt TEXT NOT NULL,
    UNIQUE(tenant,project,subject,request_key)
) STRICT;
CREATE TRIGGER knowledge_import_audit_update BEFORE UPDATE ON knowledge_import_audit
BEGIN SELECT RAISE(ABORT,'immutable audit'); END;
CREATE TRIGGER knowledge_import_audit_delete BEFORE DELETE ON knowledge_import_audit
BEGIN SELECT RAISE(ABORT,'immutable audit'); END;
CREATE TRIGGER knowledge_import_audit_replace BEFORE INSERT ON knowledge_import_audit WHEN EXISTS (
    SELECT 1 FROM knowledge_import_audit WHERE seq=NEW.seq OR
    (tenant=NEW.tenant AND project=NEW.project AND subject=NEW.subject AND request_key=NEW.request_key))
BEGIN SELECT RAISE(ABORT,'existing receipt'); END;

CREATE TRIGGER knowledge_import_provenance_update BEFORE UPDATE OF job,path,offset,file_size,file_digest,digest,byte_count ON knowledge_import_chunks
BEGIN SELECT RAISE(ABORT,'immutable chunk provenance'); END;
CREATE TRIGGER knowledge_import_provenance_delete BEFORE DELETE ON knowledge_import_chunks
WHEN (SELECT state FROM knowledge_import_jobs WHERE job=OLD.job)!='uploading'
BEGIN SELECT RAISE(ABORT,'sealed chunk provenance'); END;
CREATE TRIGGER knowledge_import_provenance_insert BEFORE INSERT ON knowledge_import_chunks
WHEN (SELECT state FROM knowledge_import_jobs WHERE job=NEW.job)!='uploading' OR EXISTS(
    SELECT 1 FROM knowledge_import_chunks WHERE rowid=NEW.rowid OR (job=NEW.job AND path=NEW.path AND offset=NEW.offset))
BEGIN SELECT RAISE(ABORT,'existing or sealed chunk'); END;
CREATE TRIGGER knowledge_import_identity BEFORE UPDATE OF job,tenant,project,subject,source,source_version,kind,
    expected_files,expected_bytes,started,base_checkpoint,base_digest,base_generation,chunk_limit ON knowledge_import_jobs
BEGIN SELECT RAISE(ABORT,'immutable import identity'); END;
CREATE TRIGGER knowledge_import_transition BEFORE UPDATE OF state,result ON knowledge_import_jobs
WHEN OLD.state!='uploading'
BEGIN SELECT RAISE(ABORT,'completed import'); END;
CREATE TRIGGER knowledge_import_remove BEFORE DELETE ON knowledge_import_jobs
BEGIN SELECT RAISE(ABORT,'retain source history'); END;
CREATE TRIGGER knowledge_import_replace BEFORE INSERT ON knowledge_import_jobs
WHEN EXISTS (SELECT 1 FROM knowledge_import_jobs WHERE job=NEW.job OR rowid=NEW.rowid OR
    (state!='cancelled' AND tenant=NEW.tenant AND project=NEW.project AND source=NEW.source AND source_version=NEW.source_version))
BEGIN SELECT RAISE(ABORT,'existing import'); END;
