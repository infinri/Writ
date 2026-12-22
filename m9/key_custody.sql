-- Apply as the key custodian in its own private rollback-journal database.
PRAGMA application_id=0x574b4331;
PRAGMA user_version=1;
CREATE TABLE key_installation(
 single INTEGER PRIMARY KEY CHECK(single=1), installation TEXT NOT NULL, generation TEXT NOT NULL,
 ledger_id TEXT NOT NULL, broker_socket TEXT NOT NULL, broker_uid INTEGER NOT NULL,
 revision INTEGER NOT NULL CHECK(revision>0)
) STRICT;
-- Only the custodian can dedicate a global key ID to an individual management scope.
CREATE TABLE key_assignment(
 key_id TEXT PRIMARY KEY, tenant TEXT NOT NULL,project TEXT NOT NULL,
 overlap_seconds INTEGER NOT NULL CHECK(overlap_seconds>0),
 created TEXT, last_used TEXT
) STRICT;
CREATE INDEX key_assignment_scope ON key_assignment(tenant,project,key_id);
CREATE TABLE key_release(
 confirmation TEXT PRIMARY KEY, valid_from INTEGER NOT NULL, expires INTEGER NOT NULL,
 evidence TEXT NOT NULL UNIQUE, revoked INTEGER NOT NULL CHECK(revoked IN (0,1)), CHECK(valid_from<expires)
) STRICT;
CREATE TABLE key_changes(
 actor TEXT NOT NULL, request_key TEXT NOT NULL, tenant TEXT NOT NULL, project TEXT NOT NULL,
 intent TEXT NOT NULL, confirmation TEXT NOT NULL UNIQUE, plan TEXT NOT NULL, custody TEXT NOT NULL,
 stepup TEXT NOT NULL, outcome TEXT, PRIMARY KEY(actor,request_key)
) STRICT;
CREATE TRIGGER key_changes_no_delete BEFORE DELETE ON key_changes BEGIN SELECT RAISE(ABORT,'retain key history'); END;
CREATE TRIGGER key_changes_immutable BEFORE UPDATE ON key_changes WHEN OLD.outcome IS NOT NULL
 OR NEW.outcome IS NULL OR NEW.actor<>OLD.actor OR NEW.request_key<>OLD.request_key OR NEW.intent<>OLD.intent
 OR NEW.tenant<>OLD.tenant OR NEW.project<>OLD.project OR NEW.confirmation<>OLD.confirmation
 OR NEW.plan<>OLD.plan OR NEW.custody<>OLD.custody OR NEW.stepup<>OLD.stepup
 BEGIN SELECT RAISE(ABORT,'retain key change evidence'); END;
