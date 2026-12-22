-- Owned by the admitted human login provider. The loopback service opens this
-- rollback-journal database read-only. Session cookies are never stored here.
PRAGMA application_id=1463964465;
PRAGMA user_version=1;
CREATE TABLE browser_issuer(single INTEGER PRIMARY KEY CHECK(single=1), identity TEXT NOT NULL,generation TEXT NOT NULL) STRICT;
CREATE TABLE browser_sessions(
  cookie_digest TEXT PRIMARY KEY NOT NULL, subject TEXT NOT NULL, tenant TEXT NOT NULL,project TEXT NOT NULL,
  credential_digest TEXT NOT NULL UNIQUE, issued INTEGER NOT NULL,expires INTEGER NOT NULL CHECK(expires>issued),
  revoked INTEGER NOT NULL CHECK(revoked IN (0,1))
) STRICT;
