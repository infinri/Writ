CREATE CONSTRAINT writ_recall_scope IF NOT EXISTS
FOR (slot:WritRecallScope) REQUIRE (slot.tenant, slot.project) IS UNIQUE
