-- Private configuration catalog of the installer. The installer alone admits bindings and candidates.
PRAGMA application_id=0x57494331;
PRAGMA user_version=1;
CREATE TABLE integration_binding (
    id INTEGER PRIMARY KEY, installation TEXT NOT NULL, generation TEXT NOT NULL, tenant TEXT NOT NULL, project TEXT NOT NULL,
    name TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('advisory-hook','bound-command','pack-staging')),
    destination TEXT NOT NULL UNIQUE, initial_digest TEXT NOT NULL,
    UNIQUE(installation,generation,tenant,project,name)
) STRICT;
CREATE TABLE integration_candidate (
    binding INTEGER NOT NULL REFERENCES integration_binding(id),
    digest TEXT NOT NULL, source_path TEXT NOT NULL, available INTEGER NOT NULL CHECK(available IN(0,1)),
    PRIMARY KEY(binding,digest)
) STRICT;
CREATE TABLE integration_selection (
    binding INTEGER NOT NULL, revision INTEGER NOT NULL, subject TEXT NOT NULL, request_key TEXT NOT NULL,
    digest TEXT NOT NULL, preview_digest TEXT NOT NULL, happened INTEGER NOT NULL,
    PRIMARY KEY(binding,revision), UNIQUE(binding,subject,request_key)
) STRICT;
CREATE TABLE integration_delivery (
    binding INTEGER NOT NULL, revision INTEGER NOT NULL, digest TEXT NOT NULL, happened INTEGER NOT NULL,
    PRIMARY KEY(binding,revision), FOREIGN KEY(binding,revision) REFERENCES integration_selection(binding,revision)
) STRICT;
CREATE TRIGGER selection_no_update BEFORE UPDATE ON integration_selection BEGIN SELECT RAISE(ABORT,'immutable selection audit'); END;
CREATE TRIGGER selection_no_delete BEFORE DELETE ON integration_selection BEGIN SELECT RAISE(ABORT,'retain selection audit'); END;
CREATE TRIGGER selection_order BEFORE INSERT ON integration_selection WHEN
    NEW.revision<>(SELECT coalesce(max(revision),0)+1 FROM integration_selection WHERE binding=NEW.binding)
    OR EXISTS(SELECT 1 FROM integration_selection WHERE binding=NEW.binding AND subject=NEW.subject AND request_key=NEW.request_key)
BEGIN SELECT RAISE(ABORT,'conflicting selection'); END;
CREATE TRIGGER delivery_no_update BEFORE UPDATE ON integration_delivery BEGIN SELECT RAISE(ABORT,'immutable delivery audit'); END;
CREATE TRIGGER delivery_no_delete BEFORE DELETE ON integration_delivery BEGIN SELECT RAISE(ABORT,'retain delivery audit'); END;
CREATE TRIGGER delivery_no_replace BEFORE INSERT ON integration_delivery WHEN EXISTS(
    SELECT 1 FROM integration_delivery WHERE binding=NEW.binding AND revision=NEW.revision)
BEGIN SELECT RAISE(ABORT,'existing delivery'); END;
CREATE TRIGGER binding_no_update BEFORE UPDATE ON integration_binding BEGIN SELECT RAISE(ABORT,'immutable binding'); END;
CREATE TRIGGER binding_no_delete BEFORE DELETE ON integration_binding BEGIN SELECT RAISE(ABORT,'retain binding'); END;
CREATE TRIGGER binding_no_replace BEFORE INSERT ON integration_binding WHEN EXISTS(
    SELECT 1 FROM integration_binding WHERE rowid=NEW.rowid OR destination=NEW.destination OR
    (installation,generation,tenant,project,name)=(NEW.installation,NEW.generation,NEW.tenant,NEW.project,NEW.name))
BEGIN SELECT RAISE(ABORT,'existing binding'); END;
