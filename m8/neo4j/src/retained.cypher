WITH slot, slot.store_id AS store_id, slot.revision AS revision,
     slot.observed_at AS observed_at, slot.digest AS digest
CALL (slot) {
    MATCH (slot)-[:WRIT_RECALL_CONTAINS]->(node:WritRecallNode)
    WITH node LIMIT $node_limit
    RETURN collect(properties(node)) AS nodes
}
CALL (slot) {
    MATCH (slot)-[:WRIT_RECALL_CONTAINS]->(source:WritRecallNode)
          -[relation:WRIT_RECALL_EDGE]->(target:WritRecallNode)
    WHERE slot IN [(target)<-[:WRIT_RECALL_CONTAINS]-(owner:WritRecallScope) | owner]
    WITH source, target, relation LIMIT $edge_limit
    RETURN collect(relation {.*, origin: source.memory_id, target: target.memory_id}) AS edges
}
RETURN slot.tenant, slot.project, store_id, revision, observed_at, digest, nodes, edges
