-- Additive extension for an existing owner-controlled management catalog.
-- Existing scoped_grants has a closed role constraint. Existing principals
-- and grant history retain their original row identities.
CREATE TABLE knowledge_curators (
    subject TEXT NOT NULL REFERENCES principals(subject),
    tenant TEXT NOT NULL,
    project TEXT NOT NULL,
    PRIMARY KEY(subject, tenant, project)
) STRICT;
CREATE TRIGGER knowledge_curator_added AFTER INSERT ON knowledge_curators BEGIN
    INSERT INTO credential_audit(happened,change,subject,tenant,project,role)
        VALUES(unixepoch(),'grant.added',NEW.subject,NEW.tenant,NEW.project,'knowledge-curator');
END;
CREATE TRIGGER knowledge_curator_removed AFTER DELETE ON knowledge_curators BEGIN
    INSERT INTO credential_audit(happened,change,subject,tenant,project,role)
        VALUES(unixepoch(),'grant.removed',OLD.subject,OLD.tenant,OLD.project,'knowledge-curator');
END;
CREATE TRIGGER knowledge_curator_update BEFORE UPDATE ON knowledge_curators BEGIN
    SELECT RAISE(ABORT,'replace grant');
END;
CREATE TRIGGER knowledge_curator_unique BEFORE INSERT ON knowledge_curators WHEN EXISTS (
    SELECT 1 FROM knowledge_curators WHERE subject=NEW.subject AND tenant=NEW.tenant AND project=NEW.project
) BEGIN SELECT RAISE(ABORT,'existing grant'); END;
