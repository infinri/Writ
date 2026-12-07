MERGE (slot:WritRecallScope {tenant: $tenant, project: $project})
ON CREATE SET slot.revision = -1
SET slot.write_lock = NOT coalesce(slot.write_lock, false)
WITH slot, coalesce(slot.digest = $digest, false) AS same
WHERE same
   OR (slot.revision = -1 AND $previous IS NULL)
   OR (slot.store_id = $store_id AND slot.digest = $previous
       AND slot.revision = $previous_revision AND slot.observed_at = $previous_observed_at
       AND slot.revision <= $revision
       AND slot.observed_at <= $observed_at
       AND (slot.revision < $revision OR slot.observed_at < $observed_at))
CALL (slot, same) {
    WITH slot, same WHERE NOT same
    CALL (slot) {
        MATCH (slot)-[:WRIT_RECALL_CONTAINS]->(source:WritRecallNode)
              -[edge:WRIT_RECALL_EDGE]->(target:WritRecallNode)
        WHERE EXISTS { (slot)-[:WRIT_RECALL_CONTAINS]->(target) }
        WITH DISTINCT edge
        DELETE edge
    }
    CALL (slot) {
        MATCH (slot)-[member:WRIT_RECALL_CONTAINS]->(old:WritRecallNode)
        DELETE member
        WITH DISTINCT old
        // A foreign membership or incident relationship aborts the entire write.
        DELETE old
    }
    SET slot.store_id = $store_id, slot.revision = $revision,
        slot.observed_at = $observed_at, slot.digest = $digest
    WITH slot
    CALL (slot) {
        UNWIND range(0, size($nodes) - 1) AS ordinal
        CREATE (slot)-[:WRIT_RECALL_CONTAINS]->(node:WritRecallNode)
        SET node = $nodes[ordinal]
        WITH ordinal, node ORDER BY ordinal
        RETURN collect(node) AS members
    }
    CALL (members) {
        UNWIND range(0, size($edges) - 1) AS ordinal
        WITH members[$endpoints[ordinal][0]] AS source,
             members[$endpoints[ordinal][1]] AS target, $edges[ordinal] AS item
        CREATE (source)-[relation:WRIT_RECALL_EDGE]->(target)
        SET relation = item
    }
}
