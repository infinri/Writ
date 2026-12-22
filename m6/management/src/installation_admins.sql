-- Only the independent credential owner writes these explicit human grants.
CREATE TABLE installation_admins (
    installation TEXT NOT NULL CHECK(length(installation) BETWEEN 1 AND 64 AND installation NOT GLOB '*[^a-zA-Z0-9._-]*'),
    tenant TEXT NOT NULL, project TEXT NOT NULL,
    subject TEXT NOT NULL REFERENCES principals(subject),
    PRIMARY KEY(installation,tenant,project,subject)
) STRICT;
CREATE TRIGGER installation_admin_insert BEFORE INSERT ON installation_admins WHEN
    NOT EXISTS(SELECT 1 FROM principals WHERE subject=NEW.subject AND realm='management' AND active=1)
    OR EXISTS(SELECT 1 FROM installation_admins WHERE rowid=NEW.rowid OR
        (installation=NEW.installation AND tenant=NEW.tenant AND project=NEW.project AND subject=NEW.subject))
BEGIN SELECT RAISE(ABORT,'invalid installation grant'); END;
CREATE TRIGGER installation_admin_update BEFORE UPDATE ON installation_admins
BEGIN SELECT RAISE(ABORT,'replace installation grant'); END;
CREATE TABLE installation_grant_sources (
    seq INTEGER PRIMARY KEY REFERENCES credential_audit(seq), installation TEXT NOT NULL
) STRICT;
CREATE TRIGGER installation_grant_source_update BEFORE UPDATE ON installation_grant_sources
BEGIN SELECT RAISE(ABORT,'immutable installation grant audit'); END;
CREATE TRIGGER installation_grant_source_remove BEFORE DELETE ON installation_grant_sources
BEGIN SELECT RAISE(ABORT,'retain installation grant audit'); END;
CREATE TRIGGER installation_grant_source_replace BEFORE INSERT ON installation_grant_sources
WHEN EXISTS(SELECT 1 FROM installation_grant_sources WHERE seq=NEW.seq)
BEGIN SELECT RAISE(ABORT,'existing installation grant audit'); END;
CREATE TRIGGER installation_admin_added AFTER INSERT ON installation_admins BEGIN
    INSERT INTO credential_audit(happened,change,subject,tenant,project,role)
    VALUES(unixepoch(),'grant.added',NEW.subject,NEW.tenant,NEW.project,'installation-admin');
    INSERT INTO installation_grant_sources VALUES(last_insert_rowid(),NEW.installation);
END;
CREATE TRIGGER installation_admin_removed AFTER DELETE ON installation_admins BEGIN
    INSERT INTO credential_audit(happened,change,subject,tenant,project,role)
    VALUES(unixepoch(),'grant.removed',OLD.subject,OLD.tenant,OLD.project,'installation-admin');
    INSERT INTO installation_grant_sources VALUES(last_insert_rowid(),OLD.installation);
END;
