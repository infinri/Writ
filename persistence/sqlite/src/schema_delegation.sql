CREATE TABLE delegation_authorities (
    tenant TEXT NOT NULL,
    project TEXT NOT NULL,
    ledger TEXT NOT NULL,
    issuer TEXT NOT NULL,
    realm TEXT NOT NULL CHECK (realm <> issuer),
    generation INTEGER NOT NULL CHECK (generation BETWEEN 1 AND 4294967295),
    writer_key TEXT NOT NULL,
    ingress_key TEXT NOT NULL CHECK (ingress_key <> writer_key),
    revision INTEGER NOT NULL CHECK (revision BETWEEN 0 AND 4096),
    history TEXT NOT NULL,
    PRIMARY KEY (tenant, project)
) STRICT, WITHOUT ROWID;

CREATE TABLE delegation_scopes (
    tenant TEXT NOT NULL,
    project TEXT NOT NULL,
    through INTEGER NOT NULL CHECK (through BETWEEN 1 AND 4096),
    PRIMARY KEY (tenant, project)
) STRICT, WITHOUT ROWID;

CREATE TABLE delegation_events (
    tenant TEXT NOT NULL,
    project TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision BETWEEN 1 AND 4096),
    session TEXT NOT NULL CHECK (length(CAST(session AS BLOB)) BETWEEN 1 AND 256),
    generation INTEGER NOT NULL CHECK (generation BETWEEN 1 AND 4294967295),
    principal TEXT CHECK (length(CAST(principal AS BLOB)) BETWEEN 1 AND 256),
    agent TEXT CHECK (length(CAST(agent AS BLOB)) BETWEEN 1 AND 256),
    parent TEXT CHECK (length(CAST(parent AS BLOB)) BETWEEN 1 AND 256),
    parent_generation INTEGER CHECK (parent_generation BETWEEN 1 AND 4294967295),
    CHECK ((parent IS NULL) = (parent_generation IS NULL)),
    CHECK (
        (principal IS NOT NULL AND agent IS NOT NULL) OR
        (principal IS NULL AND agent IS NULL AND parent IS NULL)
    ),
    PRIMARY KEY (tenant, project, revision)
) STRICT, WITHOUT ROWID;
