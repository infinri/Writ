-- Private rollback-journal database of the independent local step-up or archive-fence owner.
-- A fence attests a durable block on all runtime and acceptance uses of this project.
PRAGMA application_id=0x57414431;
PRAGMA user_version=1;
CREATE TABLE administration_authority (
    single INTEGER PRIMARY KEY CHECK(single=1),
    purpose TEXT NOT NULL CHECK(purpose IN ('stepup','archive')),
    identity TEXT NOT NULL, generation TEXT NOT NULL, head INTEGER NOT NULL CHECK(head>0)
) STRICT;
CREATE TABLE administration_evidence (
    statement TEXT PRIMARY KEY NOT NULL, head INTEGER NOT NULL,
    evidence_id TEXT NOT NULL UNIQUE, valid_from INTEGER NOT NULL, expires INTEGER NOT NULL,
    revoked INTEGER NOT NULL CHECK(revoked IN (0,1)), CHECK(expires>valid_from)
) STRICT;
