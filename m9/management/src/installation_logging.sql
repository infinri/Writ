PRAGMA application_id=1464423244;
PRAGMA user_version=1;
CREATE TABLE logging_installation (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), installation TEXT NOT NULL, generation TEXT NOT NULL,
    tenant TEXT NOT NULL, project TEXT NOT NULL
) STRICT;
CREATE TRIGGER logging_identity_update BEFORE UPDATE ON logging_installation BEGIN SELECT RAISE(ABORT,'immutable binding'); END;
CREATE TRIGGER logging_identity_remove BEFORE DELETE ON logging_installation BEGIN SELECT RAISE(ABORT,'immutable binding'); END;
CREATE TRIGGER logging_identity_replace BEFORE INSERT ON logging_installation WHEN EXISTS(SELECT 1 FROM logging_installation)
BEGIN SELECT RAISE(ABORT,'existing binding'); END;

-- These permanent version rows also constitute the settings mutation audit and replay receipts.
CREATE TABLE logging_versions (
    seq INTEGER PRIMARY KEY, component TEXT NOT NULL CHECK(component IN ('knowledge','recall','access-review','settings')),
    revision INTEGER NOT NULL CHECK(revision>0), level TEXT NOT NULL CHECK(level IN ('error','info')),
    sink TEXT NOT NULL CHECK(sink IN ('stderr','local-journal')), subject TEXT NOT NULL, happened INTEGER NOT NULL,
    request_key TEXT NOT NULL, preview_digest TEXT NOT NULL, previous_digest TEXT NOT NULL, entry_digest TEXT NOT NULL UNIQUE,
    UNIQUE(component, revision), UNIQUE(subject,request_key)
) STRICT;
CREATE TRIGGER logging_version_authority BEFORE INSERT ON logging_versions WHEN
    NEW.seq != (SELECT coalesce(max(seq),0)+1 FROM logging_versions)
    OR NEW.previous_digest != coalesce((SELECT entry_digest FROM logging_versions ORDER BY seq DESC LIMIT 1),'genesis')
    OR NEW.revision != (SELECT coalesce(max(revision),0)+1 FROM logging_versions WHERE component=NEW.component)
    OR EXISTS(SELECT 1 FROM logging_versions WHERE seq=NEW.seq OR (subject=NEW.subject AND request_key=NEW.request_key))
BEGIN SELECT RAISE(ABORT,'existing or out-of-order settings version'); END;
CREATE TRIGGER logging_version_update BEFORE UPDATE ON logging_versions BEGIN SELECT RAISE(ABORT,'immutable settings audit'); END;
CREATE TRIGGER logging_version_remove BEFORE DELETE ON logging_versions BEGIN SELECT RAISE(ABORT,'retain settings audit'); END;
-- Fixed local sink for non-security process diagnostics. No free-form message fields.
CREATE TABLE component_log (
    seq INTEGER PRIMARY KEY, occurred INTEGER NOT NULL, component TEXT NOT NULL CHECK(component IN ('knowledge','recall','access-review','settings')),
    level TEXT NOT NULL CHECK(level IN ('error','info')), result TEXT NOT NULL CHECK(result IN ('completed','refused'))
) STRICT;
CREATE TRIGGER component_log_bound AFTER INSERT ON component_log
BEGIN DELETE FROM component_log WHERE seq <= NEW.seq-1024 OR occurred < NEW.occurred-14*86400; END;
