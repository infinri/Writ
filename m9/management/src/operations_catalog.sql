-- Separately owned installation observations. The management service is a
-- read-only consumer. Publishers update their current observations atomically.
PRAGMA application_id=1465012035;
PRAGMA user_version=1;
CREATE TABLE installation_observer(
 single INTEGER PRIMARY KEY CHECK(single=1),identity TEXT NOT NULL,generation TEXT NOT NULL
) STRICT;
CREATE TABLE observed_integrations(
 tenant TEXT NOT NULL,project TEXT NOT NULL,adapter TEXT NOT NULL,host TEXT NOT NULL,
 version TEXT NOT NULL,source_digest TEXT NOT NULL,observed_at INTEGER NOT NULL,valid_until INTEGER NOT NULL,
 CHECK(observed_at>=0 AND valid_until>observed_at),PRIMARY KEY(tenant,project,adapter)
) STRICT,WITHOUT ROWID;
CREATE TABLE component_health(
 tenant TEXT NOT NULL,project TEXT NOT NULL,component TEXT NOT NULL
 CHECK(component IN ('kernel','broker','adapters','indexes','graph')),
 status TEXT NOT NULL CHECK(status IN ('HEALTHY','DEGRADED','UNAVAILABLE','UNKNOWN')),
 checked_at INTEGER NOT NULL CHECK(checked_at>=0),interval_seconds INTEGER NOT NULL
 CHECK(interval_seconds BETWEEN 1 AND 86400),source_digest TEXT NOT NULL,
 PRIMARY KEY(tenant,project,component)
) STRICT,WITHOUT ROWID;
-- The installation observer admits a continuously held approval socket over an exact source configuration.
CREATE TABLE admitted_approval_channels(
 tenant TEXT NOT NULL, project TEXT NOT NULL, config_digest TEXT NOT NULL,
 admission_digest TEXT NOT NULL, observed_at INTEGER NOT NULL CHECK(observed_at>=0),
 valid_until INTEGER NOT NULL CHECK(valid_until>observed_at), PRIMARY KEY(tenant,project)
) STRICT,WITHOUT ROWID;
