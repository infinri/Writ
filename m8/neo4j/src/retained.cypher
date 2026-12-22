WITH slot, slot.store_id AS store_id, slot.revision AS revision,
     slot.observed_at AS observed_at, slot.digest AS digest
CALL (slot) {
    MATCH (slot)-[:WRIT_RECALL_CONTAINS]->(node:WritRecallNode)
    WITH node LIMIT $node_limit
    // An unexpected property still fails deserialization. Keep the invalid row
    // as an empty list because collect() would discard null.
    RETURN collect(CASE WHEN size(keys(node)) = 4
        THEN [node.memory_id, node.revision, node.visible_from, node.visible_until]
        ELSE [] END) AS nodes
}
CALL (slot) {
    MATCH (slot)-[:WRIT_RECALL_CONTAINS]->(source:WritRecallNode)
          -[relation:WRIT_RECALL_EDGE]->(target:WritRecallNode)
    WHERE EXISTS { (slot)-[:WRIT_RECALL_CONTAINS]->(target) }
    WITH source, target, relation LIMIT $edge_limit
    RETURN collect(CASE
        WHEN size(keys(relation)) = 8 AND relation.origin = source.memory_id
             AND relation.target = target.memory_id
        THEN [source.memory_id, relation.origin_revision, target.memory_id,
              relation.target_revision, relation.relation, relation.source_id,
              relation.evidence_sha256, relation.observed_at]
        ELSE [] END) AS edges
}
RETURN slot.tenant, slot.project, store_id, revision, observed_at, digest, nodes, edges
