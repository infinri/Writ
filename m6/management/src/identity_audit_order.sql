-- Install inside the catalog owner's transaction. Preserve existing event
-- identifiers, including holes. A retained export head must stay immutable.
CREATE TRIGGER credential_audit_sequence_unique BEFORE INSERT ON credential_audit
WHEN NEW.seq > 0 AND EXISTS (SELECT 1 FROM credential_audit WHERE seq=NEW.seq)
BEGIN SELECT RAISE(ABORT, 'existing audit sequence'); END;

-- After insert SQLite has assigned the final sequence, including when the
-- writer omitted its rowid. Reject explicit backfill into a historical gap.
CREATE TRIGGER credential_audit_sequence_forward AFTER INSERT ON credential_audit
WHEN NEW.seq <= 0 OR NEW.seq < (SELECT max(seq) FROM credential_audit)
BEGIN SELECT RAISE(ABORT, 'audit sequence must advance'); END;
