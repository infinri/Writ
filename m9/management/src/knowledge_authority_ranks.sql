-- Optional ranking input owned by the authenticated scope-policy publisher.
-- Ranks apply only to classified sources admitted under this exact policy.
CREATE TABLE IF NOT EXISTS knowledge_authority_ranks (
    tenant TEXT NOT NULL, project TEXT NOT NULL, policy_digest TEXT NOT NULL,
    authority_level TEXT NOT NULL, authority_rank INTEGER NOT NULL CHECK(authority_rank BETWEEN 0 AND 255),
    PRIMARY KEY(tenant,project,policy_digest,authority_level)
) STRICT;
