-- Add to the selected read-only audit replica under the replica owner's identity.
-- Bind the existing source ledger before projecting a verified archive.
CREATE TABLE audit_workflow_source (
    single INTEGER PRIMARY KEY CHECK(single=1),
    ledger_id TEXT NOT NULL
) STRICT;
CREATE TABLE audit_workflow_events (
    tenant TEXT NOT NULL,
    project TEXT NOT NULL,
    sequence INTEGER NOT NULL CHECK(sequence>0),
    ledger_id TEXT NOT NULL,
    workflow_id TEXT NOT NULL,
    cause TEXT NOT NULL CHECK(cause IN ('create','artifact','promote')),
    previous_state TEXT,
    next_state TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK(revision>=0),
    receipt_id TEXT,
    consumed_record TEXT,
    fingerprint TEXT,
    archive_sha256 TEXT NOT NULL,
    PRIMARY KEY(tenant,project,sequence)
) STRICT, WITHOUT ROWID;
CREATE TABLE audit_workflow_proofs (
    tenant TEXT NOT NULL,
    project TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    attestations TEXT NOT NULL,
    signoffs TEXT NOT NULL,
    archive_sha256 TEXT NOT NULL,
    authorization TEXT NOT NULL,
    PRIMARY KEY(tenant,project,sequence),
    FOREIGN KEY (tenant,project,sequence) REFERENCES audit_workflow_events
) STRICT, WITHOUT ROWID;

-- Refusal sequences belong to the original refusal stream, separate from commits.
CREATE TABLE audit_workflow_attempts (
    tenant TEXT NOT NULL,
    project TEXT NOT NULL,
    sequence INTEGER NOT NULL CHECK(sequence>0),
    ledger_id TEXT NOT NULL,
    facts TEXT NOT NULL,
    archive_sha256 TEXT NOT NULL,
    PRIMARY KEY(tenant,project,sequence)
) STRICT, WITHOUT ROWID;
