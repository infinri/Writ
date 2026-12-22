//! Count source-erasure impact against both the current authority and the actual
//! retained graph. A mismatch makes the preview unavailable.
use super::*;
use std::collections::{BTreeMap, BTreeSet};

impl Neo4jGraphPort {
    /// The source owner provides exact observation/digest membership and the
    /// subset of digests that would lose their last independent source.
    pub async fn source_deletion_impact(
        &self,
        authority: &SqliteAuthority,
        sources: &BTreeSet<String>,
        members: &BTreeMap<String, BTreeSet<String>>,
        exclusive: &BTreeSet<String>,
        now: i64,
    ) -> Result<serde_json::Value, GraphError> {
        let scope = &authority.scope;
        let retained = self.retained_checkpoint(scope, now).await?;
        let matches = |source: &str, digest: &str| -> Result<bool, GraphError> {
            if !sources.contains(source) {
                return Ok(false);
            }
            if !members
                .get(digest)
                .is_some_and(|origins| origins.contains(source))
            {
                return Err(GraphError::Unavailable);
            }
            Ok(true)
        };
        let (projection, state_digest, dependent, revisions, reviewed, stored_edges) = authority
            .with_verified_state(scope, now, |_, index, raw, state_digest| {
                if index.binding != retained.binding {
                    return Err(GraphError::Unavailable);
                }
                let state: State =
                    serde_json::from_str(raw).map_err(|_| GraphError::Unavailable)?;
                let captured: HashMap<_, _> = state
                    .capture_history
                    .iter()
                    .map(|e| (e.memory_id.as_str(), e.at))
                    .collect();
                let corrected: HashMap<_, _> = state
                    .correction_history
                    .iter()
                    .map(|e| ((e.memory_id.as_str(), e.successor_revision), e.at))
                    .collect();
                let marks = reviewed_revisions(&state.source_reviews, index.binding.revision)?;
                let mut reviewed = 0;
                let mut memories = HashSet::new();
                let mut revisions = 0usize;
                for memory in &state.memories {
                    let c = &memory.consent;
                    if c.granted_at.max(c.evidence.observed_at) > now
                        || captured
                            .get(c.memory_id.as_str())
                            .is_some_and(|at| *at > now)
                        || corrected
                            .get(&(c.memory_id.as_str(), c.revision))
                            .is_some_and(|at| *at > now)
                    {
                        continue;
                    }
                    let mut refers = matches(&c.evidence.source_id, &c.evidence.evidence_sha256)?;
                    if !refers && c.record_kind.is_some() {
                        let text: String = serde_json::from_str(memory.text.get())
                            .map_err(|_| GraphError::Unavailable)?;
                        refers = writer::record_references(c, &text)?
                            .iter()
                            .any(|digest| exclusive.contains(digest));
                    }
                    if refers {
                        memories.insert(c.memory_id.as_str());
                        revisions += 1;
                        reviewed +=
                            usize::from(marks.contains(&(c.memory_id.as_str(), c.revision)));
                    }
                }
                let mut stored_edges = 0;
                for row in &state.edges {
                    if row.evidence.observed_at <= now
                        && matches(&row.evidence.source_id, &row.evidence.evidence_sha256)?
                    {
                        stored_edges += 1;
                    }
                }
                Ok((
                    index.projection_snapshot(retained.observed_at, self.limits())?,
                    state_digest,
                    memories.len(),
                    revisions,
                    reviewed,
                    stored_edges,
                ))
            })?;
        let mut endpoints = HashSet::new();
        let mut edges = 0usize;
        for edge in &projection.edges {
            if edge.observed_at <= now && matches(&edge.source_id, &edge.evidence_sha256)? {
                edges += 1;
                endpoints.insert((&edge.origin, edge.origin_revision));
                endpoints.insert((&edge.target, edge.target_revision));
            }
        }
        let nodes = endpoints.len();
        self.verify_restore_with_authority(&retained, projection)
            .await?;
        let current = authority.restore_checkpoint()?;
        if current.binding != retained.binding || current.state_sha256 != state_digest {
            return Err(GraphError::Unavailable);
        }
        Ok(
            serde_json::json!({"recorded_at":now,"graph_observed_at":retained.observed_at,
            "store_id":retained.binding.store_id,"revision":retained.binding.revision,
            "graph_digest":retained.digest,"recall_state_digest":state_digest,"graph_edges":edges,
            "graph_endpoints":nodes,"stored_edges":stored_edges,"dependent_memories":dependent,
            "dependent_revisions":revisions,"reviewed_revisions":reviewed}),
        )
    }
}
