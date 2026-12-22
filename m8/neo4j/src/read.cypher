MATCH (slot:WritRecallScope {tenant: $tenant, project: $project})
WHERE slot.observed_at <= $at
