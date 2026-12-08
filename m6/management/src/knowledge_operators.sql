-- Additive extension for an existing owner-controlled management catalog.
-- Existing scoped_grants has a closed role constraint. Existing principals
-- and grant history retain their original row identities.
CREATE TABLE knowledge_operators (
    subject TEXT NOT NULL REFERENCES principals(subject),
    tenant TEXT NOT NULL,
    project TEXT NOT NULL,
    PRIMARY KEY(subject, tenant, project)
) STRICT;
CREATE TRIGGER knowledge_operator_added AFTER INSERT ON knowledge_operators BEGIN
    INSERT INTO credential_audit(happened,change,subject,tenant,project,role)
        VALUES(unixepoch(),'grant.added',NEW.subject,NEW.tenant,NEW.project,'operator');
END;
CREATE TRIGGER knowledge_operator_removed AFTER DELETE ON knowledge_operators BEGIN
    INSERT INTO credential_audit(happened,change,subject,tenant,project,role)
        VALUES(unixepoch(),'grant.removed',OLD.subject,OLD.tenant,OLD.project,'operator');
END;
CREATE TRIGGER knowledge_operator_update BEFORE UPDATE ON knowledge_operators BEGIN
    SELECT RAISE(ABORT,'replace grant');
END;
CREATE TRIGGER knowledge_operator_unique BEFORE INSERT ON knowledge_operators WHEN EXISTS (
    SELECT 1 FROM knowledge_operators WHERE subject=NEW.subject AND tenant=NEW.tenant AND project=NEW.project
) BEGIN SELECT RAISE(ABORT,'existing grant'); END;
