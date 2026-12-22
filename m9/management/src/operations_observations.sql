-- Apply to the pinned installation observer. The management process reads only.
CREATE TABLE IF NOT EXISTS metric_event(
 tenant TEXT NOT NULL, project TEXT NOT NULL, component TEXT NOT NULL,
 event_id TEXT NOT NULL, occurred_at INTEGER NOT NULL CHECK(occurred_at>=0),
 kind TEXT NOT NULL CHECK(kind IN ('operation','decision','broker')),
 failed INTEGER NOT NULL CHECK(failed IN (0,1)),
 duration_us INTEGER CHECK(duration_us BETWEEN 0 AND 9007199254740991),
 outcome TEXT CHECK(outcome IN ('observed_success','observed_failure','unknown_reconcile')),
 CHECK((outcome IS NOT NULL)=(kind='broker')),
 PRIMARY KEY(tenant,project,component,event_id)
) STRICT,WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS metric_event_time ON metric_event(tenant,project,component,occurred_at);
CREATE TABLE IF NOT EXISTS resource_sample(
 tenant TEXT NOT NULL,project TEXT NOT NULL,component TEXT NOT NULL,
 sampled_at INTEGER NOT NULL CHECK(sampled_at>=0),rss_bytes INTEGER NOT NULL CHECK(rss_bytes>=0),
 disk_bytes INTEGER NOT NULL CHECK(disk_bytes>=0),PRIMARY KEY(tenant,project,component,sampled_at)
) STRICT,WITHOUT ROWID;
-- Complete views per authorized subject. Source adapters publish the head and
-- its rows in one transaction, clearing obsolete rows before committing.
CREATE TABLE IF NOT EXISTS warning_snapshot(
 tenant TEXT NOT NULL,project TEXT NOT NULL,subject TEXT NOT NULL,class TEXT NOT NULL
 CHECK(class IN ('pending_approval','expiring_key','stale_index','unknown_effect','unverified_integration')),
 observed_at INTEGER NOT NULL CHECK(observed_at>=0),valid_until INTEGER NOT NULL CHECK(valid_until>observed_at),
 installation TEXT,
 digest TEXT NOT NULL,pending_count INTEGER CHECK(pending_count BETWEEN 0 AND 9007199254740991),
 CHECK((class='expiring_key')=(installation IS NOT NULL)),
 CHECK((class='pending_approval')=(pending_count IS NOT NULL)),PRIMARY KEY(tenant,project,subject,class)
) STRICT,WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS warning_item(
 tenant TEXT NOT NULL,project TEXT NOT NULL,subject TEXT NOT NULL,class TEXT NOT NULL CHECK(class!='pending_approval'),
 snapshot TEXT NOT NULL,reference TEXT NOT NULL,PRIMARY KEY(tenant,project,subject,class,snapshot,reference)
) STRICT,WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS metric_cursor(
 tenant TEXT NOT NULL,project TEXT NOT NULL,source TEXT NOT NULL,sequence INTEGER NOT NULL,
 last_event TEXT NOT NULL,PRIMARY KEY(tenant,project,source)
) STRICT,WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS unresolved_observation(
 tenant TEXT NOT NULL,project TEXT NOT NULL,source TEXT NOT NULL,attempt TEXT NOT NULL,
 PRIMARY KEY(tenant,project,source,attempt)
) STRICT,WITHOUT ROWID;
-- Capability-level evidence supplied by the scoped host-observation owner.
-- A live qualification verdict is published only by the separately designated SR-06 authority.
CREATE TABLE IF NOT EXISTS adapter_coverage (
 tenant TEXT NOT NULL, project TEXT NOT NULL, adapter TEXT NOT NULL, host_version TEXT NOT NULL,
 source_digest TEXT NOT NULL, ordinal INTEGER NOT NULL, capability TEXT, event TEXT NOT NULL,
 tool_name TEXT, tool_variant TEXT, environment TEXT NOT NULL,
 interceptor TEXT NOT NULL CHECK(interceptor IN ('hook','permission_prompt','broker_effect_path','none')),
 can_observe INTEGER NOT NULL CHECK(can_observe IN (0,1)), can_prevent INTEGER NOT NULL CHECK(can_prevent IN (0,1)),
 evidence_kind TEXT NOT NULL CHECK(evidence_kind IN ('fixture','observed')), test_id TEXT NOT NULL,
 PRIMARY KEY(tenant,project,adapter,host_version,source_digest,ordinal),
 CHECK(interceptor!='none' OR (can_observe=0 AND can_prevent=0)), CHECK(event!='after_tool' OR can_prevent=0)
) STRICT,WITHOUT ROWID;

-- The observer reports the installation's selected profile and the public
-- metadata observed from each owner. NULL means the source was unavailable.
CREATE TABLE IF NOT EXISTS security_posture(
 tenant TEXT NOT NULL, project TEXT NOT NULL, installation TEXT NOT NULL,
 observed_at INTEGER NOT NULL, valid_until INTEGER NOT NULL CHECK(valid_until>observed_at),
 source_digest TEXT NOT NULL,
 selected_profile TEXT CHECK(selected_profile IN ('broker-enforced','hook-integrated/advisory')),
 unverified_known INTEGER NOT NULL CHECK(unverified_known IN (0,1)),
 keys_known INTEGER NOT NULL CHECK(keys_known IN (0,1)),
 risks_known INTEGER NOT NULL CHECK(risks_known IN (0,1)),
 PRIMARY KEY(tenant,project,installation)
) STRICT,WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS security_posture_item(
 tenant TEXT NOT NULL, project TEXT NOT NULL, installation TEXT NOT NULL,
 source_digest TEXT NOT NULL, category TEXT NOT NULL CHECK(category IN ('key_expiry','open_risk_acceptances','unverified_items')),
 reference TEXT NOT NULL, expires TEXT, CHECK((category='key_expiry')=(expires IS NOT NULL)),
 PRIMARY KEY(tenant,project,installation,source_digest,category,reference)
) STRICT,WITHOUT ROWID;
