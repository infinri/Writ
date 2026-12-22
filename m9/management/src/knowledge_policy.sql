-- The management service opens the policy owner's database read-only.
-- The publisher replaces the header and all its source windows in one transaction.
PRAGMA application_id=1464553521;
PRAGMA user_version=1;
CREATE TABLE knowledge_publications (
    tenant TEXT NOT NULL, project TEXT NOT NULL,
    policy_digest TEXT NOT NULL,
    checkpoint_revision INTEGER NOT NULL CHECK(checkpoint_revision >= 0),
    checkpoint_digest TEXT NOT NULL,
    generation INTEGER NOT NULL CHECK(generation > 0),
    PRIMARY KEY(tenant,project)
) STRICT;
CREATE TABLE knowledge_sources (
    tenant TEXT NOT NULL, project TEXT NOT NULL,
    source_ref TEXT NOT NULL, observed_from INTEGER NOT NULL CHECK(observed_from >= 0),
    observed_through INTEGER NOT NULL CHECK(observed_through >= observed_from),
    PRIMARY KEY(tenant,project,source_ref),
    FOREIGN KEY(tenant,project) REFERENCES knowledge_publications(tenant,project) ON DELETE CASCADE
) STRICT;
