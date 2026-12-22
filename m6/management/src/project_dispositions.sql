-- Add to the existing private credential catalog after local_administration.sql.
CREATE TABLE local_deleted_projects (
    tenant TEXT NOT NULL, project TEXT NOT NULL, PRIMARY KEY(tenant,project),
    FOREIGN KEY(tenant,project) REFERENCES local_projects(tenant,project)
) STRICT, WITHOUT ROWID;
CREATE TRIGGER local_deleted_project_requires_archive BEFORE INSERT ON local_deleted_projects
WHEN NOT EXISTS(SELECT 1 FROM local_projects WHERE tenant=NEW.tenant AND project=NEW.project AND archived=1)
BEGIN SELECT RAISE(ABORT,'archive first'); END;
CREATE TRIGGER local_deleted_project_no_update BEFORE UPDATE ON local_deleted_projects BEGIN SELECT RAISE(ABORT,'permanent tombstone'); END;
CREATE TRIGGER local_deleted_project_no_delete BEFORE DELETE ON local_deleted_projects BEGIN SELECT RAISE(ABORT,'permanent tombstone'); END;
CREATE TRIGGER local_retired_no_update BEFORE UPDATE ON local_projects WHEN EXISTS(
    SELECT 1 FROM local_deleted_projects WHERE tenant=OLD.tenant AND project=OLD.project)
BEGIN SELECT RAISE(ABORT,'retired project'); END;
CREATE TRIGGER local_retired_no_delete BEFORE DELETE ON local_projects WHEN EXISTS(
    SELECT 1 FROM local_deleted_projects WHERE tenant=OLD.tenant AND project=OLD.project)
BEGIN SELECT RAISE(ABORT,'retired project'); END;
CREATE TRIGGER local_retired_no_replace BEFORE INSERT ON local_projects WHEN EXISTS(
    SELECT 1 FROM local_deleted_projects WHERE tenant=NEW.tenant AND project=NEW.project)
BEGIN SELECT RAISE(ABORT,'retired project'); END;

-- Additive extension for an existing owner-controlled management catalog.
-- Existing scoped_grants has a closed role constraint. Existing principals
-- and grant history retain their original row identities.
CREATE TABLE integration_admins (
    subject TEXT NOT NULL REFERENCES principals(subject),
    tenant TEXT NOT NULL,
    project TEXT NOT NULL,
    PRIMARY KEY(subject, tenant, project)
) STRICT;
CREATE TRIGGER integration_admin_added AFTER INSERT ON integration_admins BEGIN
    INSERT INTO credential_audit(happened,change,subject,tenant,project,role)
        VALUES(unixepoch(),'grant.added',NEW.subject,NEW.tenant,NEW.project,'integration-admin');
END;
CREATE TRIGGER integration_admin_removed AFTER DELETE ON integration_admins BEGIN
    INSERT INTO credential_audit(happened,change,subject,tenant,project,role)
        VALUES(unixepoch(),'grant.removed',OLD.subject,OLD.tenant,OLD.project,'integration-admin');
END;
CREATE TRIGGER integration_admin_update BEFORE UPDATE ON integration_admins BEGIN
    SELECT RAISE(ABORT,'replace grant');
END;
CREATE TRIGGER integration_admin_unique BEFORE INSERT ON integration_admins WHEN EXISTS (
    SELECT 1 FROM integration_admins WHERE subject=NEW.subject AND tenant=NEW.tenant AND project=NEW.project
) BEGIN SELECT RAISE(ABORT,'existing grant'); END;
