-- Independent policy roster and per-owner disposition read interfaces. Each owner maintains its own database.
PRAGMA application_id=0x57504431;
PRAGMA user_version=1;
CREATE TABLE project_authority (
    single INTEGER PRIMARY KEY CHECK(single=1), identity TEXT NOT NULL, generation TEXT NOT NULL,
    head INTEGER NOT NULL CHECK(head>0)
) STRICT;
CREATE TABLE project_retention (
    tenant TEXT NOT NULL, project TEXT NOT NULL, head INTEGER NOT NULL,
    policy_digest TEXT NOT NULL, complete INTEGER NOT NULL CHECK(complete IN (0,1)),
    legal_hold INTEGER NOT NULL CHECK(legal_hold IN (0,1)), eligible_at INTEGER NOT NULL,
    valid_from INTEGER NOT NULL, expires INTEGER NOT NULL CHECK(expires>valid_from),
    PRIMARY KEY(tenant,project)
) STRICT, WITHOUT ROWID;
CREATE TABLE project_owner_roster (
    tenant TEXT NOT NULL, project TEXT NOT NULL, head INTEGER NOT NULL,
    owner TEXT NOT NULL, generation TEXT NOT NULL, class TEXT NOT NULL
    CHECK(class IN ('security-audit','operational-logs','metrics-traces','knowledge-memory','backup-media','project-state')),
    PRIMARY KEY(tenant,project,head,owner,class)
) STRICT, WITHOUT ROWID;
CREATE TABLE project_data_disposition (
    tenant TEXT NOT NULL, project TEXT NOT NULL, head INTEGER NOT NULL,
    class TEXT NOT NULL, policy_digest TEXT NOT NULL, evidence_digest TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK(outcome IN ('preserved-by-owner','erased','no-data')),
    held INTEGER NOT NULL CHECK(held IN (0,1)), open_reference INTEGER NOT NULL CHECK(open_reference IN (0,1)),
    eligible_at INTEGER NOT NULL, valid_from INTEGER NOT NULL, expires INTEGER NOT NULL CHECK(expires>valid_from),
    PRIMARY KEY(tenant,project,head,class)
) STRICT, WITHOUT ROWID;
