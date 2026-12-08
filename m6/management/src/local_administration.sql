-- Additive migration on the independent management credential owner's catalog.
-- The installation owner supplies this single binding. No account or grant is seeded.
CREATE TABLE local_admin_installation (
 single INTEGER PRIMARY KEY CHECK(single=1), installation TEXT NOT NULL, generation TEXT NOT NULL, tenant TEXT NOT NULL
) STRICT;
CREATE TRIGGER local_admin_no_rebind BEFORE UPDATE ON local_admin_installation BEGIN SELECT RAISE(ABORT,'immutable installation'); END;
CREATE TRIGGER local_admin_no_remove BEFORE DELETE ON local_admin_installation BEGIN SELECT RAISE(ABORT,'immutable installation'); END;
CREATE TRIGGER local_admin_no_replace BEFORE INSERT ON local_admin_installation WHEN EXISTS(SELECT 1 FROM local_admin_installation)
 BEGIN SELECT RAISE(ABORT,'existing installation'); END;
CREATE TABLE local_projects (
 tenant TEXT NOT NULL, project TEXT NOT NULL, display_name TEXT NOT NULL, archived INTEGER NOT NULL CHECK(archived IN (0,1)),
 PRIMARY KEY(tenant,project)
) STRICT,WITHOUT ROWID;
-- Current directory membership grants no permission. Import only actual, preexisting scoped accounts.
CREATE TABLE local_tenant_accounts(tenant TEXT NOT NULL,subject TEXT NOT NULL REFERENCES principals(subject),
 PRIMARY KEY(tenant,subject)) STRICT,WITHOUT ROWID;
CREATE TRIGGER local_admin_adopt_scopes AFTER INSERT ON local_admin_installation BEGIN
 INSERT INTO local_projects SELECT DISTINCT tenant,project,project,0 FROM (
   SELECT tenant,project FROM scoped_grants UNION SELECT tenant,project FROM knowledge_curators
   UNION SELECT tenant,project FROM memory_stewards UNION SELECT tenant,project FROM knowledge_operators)
 WHERE tenant=NEW.tenant;
 INSERT INTO local_tenant_accounts SELECT DISTINCT g.tenant,g.subject FROM (
   SELECT tenant,subject FROM scoped_grants UNION SELECT tenant,subject FROM knowledge_curators
   UNION SELECT tenant,subject FROM memory_stewards UNION SELECT tenant,subject FROM knowledge_operators)
 g JOIN principals p USING(subject) WHERE g.tenant=NEW.tenant AND p.realm='management' AND p.active=1;
END;
CREATE TABLE local_project_accounts (
 tenant TEXT NOT NULL, project TEXT NOT NULL, subject TEXT NOT NULL REFERENCES principals(subject),
 active INTEGER NOT NULL CHECK(active IN (0,1)), PRIMARY KEY(tenant,project,subject)
) STRICT,WITHOUT ROWID;
CREATE TABLE local_admin_changes(
 seq INTEGER PRIMARY KEY, tenant TEXT NOT NULL, project TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision>0),
 subject TEXT NOT NULL, request_key TEXT NOT NULL, intent TEXT NOT NULL, before_state TEXT NOT NULL,
 after_state TEXT NOT NULL, confirmation TEXT NOT NULL, previous TEXT NOT NULL, happened INTEGER NOT NULL, digest TEXT NOT NULL UNIQUE, evidence TEXT NOT NULL, credential_digest TEXT NOT NULL,
 UNIQUE(tenant,project,revision), UNIQUE(subject,request_key)
) STRICT;
CREATE TRIGGER local_admin_event_update BEFORE UPDATE ON local_admin_changes BEGIN SELECT RAISE(ABORT,'immutable administration event'); END;
CREATE TRIGGER local_admin_event_delete BEFORE DELETE ON local_admin_changes BEGIN SELECT RAISE(ABORT,'retain administration event'); END;
CREATE TRIGGER local_admin_event_order BEFORE INSERT ON local_admin_changes WHEN
 NEW.seq<>(SELECT coalesce(max(seq),0)+1 FROM local_admin_changes)
 OR NEW.previous<>coalesce((SELECT digest FROM local_admin_changes ORDER BY seq DESC LIMIT 1),'genesis')
 OR NEW.revision<>(SELECT coalesce(max(revision),0)+1 FROM local_admin_changes WHERE tenant=NEW.tenant AND project=NEW.project)
 OR EXISTS(SELECT 1 FROM local_admin_changes WHERE (subject=NEW.subject AND request_key=NEW.request_key) OR digest=NEW.digest)
 BEGIN SELECT RAISE(ABORT,'out of order administration event'); END;
