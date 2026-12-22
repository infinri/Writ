-- Interface for a designated LOCAL authority. Apply separately in each owner's
-- private store. The management service opens each such store read-only.
PRAGMA application_id=1465009201;
PRAGMA user_version=1;
CREATE TABLE source_authority (
  single INTEGER PRIMARY KEY CHECK(single=1), kind TEXT NOT NULL CHECK(kind IN ('hold','task','approval','stepup','media','archive')),
  identity TEXT NOT NULL, generation TEXT NOT NULL, head INTEGER NOT NULL CHECK(head>0)
) STRICT;
CREATE TABLE source_eligibility (
  tenant TEXT NOT NULL, project TEXT NOT NULL, source_kind TEXT NOT NULL, source TEXT NOT NULL,
  head INTEGER NOT NULL, policy_digest TEXT NOT NULL, checkpoint_digest TEXT NOT NULL,
  generation INTEGER NOT NULL, blocked INTEGER NOT NULL CHECK(blocked IN (0,1)),
  valid_from INTEGER NOT NULL, valid_until INTEGER NOT NULL CHECK(valid_until>valid_from),
  PRIMARY KEY(tenant,project,source_kind,source)
) STRICT;
CREATE TABLE source_stepup (
  proof_id TEXT PRIMARY KEY NOT NULL, statement TEXT NOT NULL, head INTEGER NOT NULL,
  authenticated_at INTEGER NOT NULL, expires INTEGER NOT NULL CHECK(expires>authenticated_at),
  revoked INTEGER NOT NULL CHECK(revoked IN (0,1))
) STRICT;

-- The independently administered media custodian attests coverage and final
-- disposition for backup copies and all copies outside the registered catalogs.
CREATE TABLE source_media_approval (
    plan TEXT NOT NULL,head INTEGER NOT NULL,evidence_digest TEXT NOT NULL,
    authorize_replace INTEGER NOT NULL CHECK(authorize_replace IN (0,1)),
    external_copies_resolved INTEGER NOT NULL CHECK(external_copies_resolved IN (0,1)),
    valid_from INTEGER NOT NULL,valid_until INTEGER NOT NULL CHECK(valid_until>valid_from),
    PRIMARY KEY(plan,head)
) STRICT;

-- A designated independent custodian anchors the complete original scoped
-- decision-evidence journal. Management never writes these records or pins.
CREATE TABLE source_decision_head (
    tenant TEXT NOT NULL,project TEXT NOT NULL,head INTEGER NOT NULL,through_sequence INTEGER NOT NULL CHECK(through_sequence>=0),
    archive_digest TEXT NOT NULL,coverage_evidence TEXT NOT NULL,complete INTEGER NOT NULL CHECK(complete IN (0,1)),
    PRIMARY KEY(tenant,project)
) STRICT,WITHOUT ROWID;
CREATE TABLE source_decision_records (
    tenant TEXT NOT NULL,project TEXT NOT NULL,sequence INTEGER NOT NULL CHECK(sequence>0),
    document BLOB NOT NULL CHECK(length(document) BETWEEN 1 AND 65536),PRIMARY KEY(tenant,project,sequence)
) STRICT,WITHOUT ROWID;
