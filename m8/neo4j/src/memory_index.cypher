CREATE INDEX writ_recall_memory_id IF NOT EXISTS
FOR (node:WritRecallNode) ON (node.memory_id)
