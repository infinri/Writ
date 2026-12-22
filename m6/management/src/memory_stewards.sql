-- Additive extension for an existing owner-controlled management catalog.
-- Existing scoped_grants has a closed role constraint. Existing principals
-- and grant history retain their original row identities.
CREATE TABLE memory_stewards (
    subject TEXT NOT NULL REFERENCES principals(subject),
    tenant TEXT NOT NULL,
    project TEXT NOT NULL,
    PRIMARY KEY(subject, tenant, project)
) STRICT;
CREATE TRIGGER memory_steward_added AFTER INSERT ON memory_stewards BEGIN
    INSERT INTO credential_audit(happened,change,subject,tenant,project,role)
        VALUES(unixepoch(),'grant.added',NEW.subject,NEW.tenant,NEW.project,'memory-steward');
END;
CREATE TRIGGER memory_steward_removed AFTER DELETE ON memory_stewards BEGIN
    INSERT INTO credential_audit(happened,change,subject,tenant,project,role)
        VALUES(unixepoch(),'grant.removed',OLD.subject,OLD.tenant,OLD.project,'memory-steward');
END;
CREATE TRIGGER memory_steward_update BEFORE UPDATE ON memory_stewards BEGIN
    SELECT RAISE(ABORT,'replace grant');
END;
CREATE TRIGGER memory_steward_unique BEFORE INSERT ON memory_stewards WHEN EXISTS (
    SELECT 1 FROM memory_stewards WHERE subject=NEW.subject AND tenant=NEW.tenant AND project=NEW.project
) BEGIN SELECT RAISE(ABORT,'existing grant'); END;
