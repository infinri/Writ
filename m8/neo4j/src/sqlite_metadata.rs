//! Metadata-only projection of the authoritative Recall state for scope-checked management.
use super::{Evidence, IndexedView, SqliteAuthority};
use crate::{AuthorityReadPort, AuthorityView, Binding, Edge, GraphError, Memory, Scope};
use serde_json::{json, Value};
use std::path::Path;

pub(super) struct ManagementMetadata {
    pub(super) provenance: Evidence,
    pub(super) needs_review: bool,
    pub(super) knowledge_class: Option<super::KnowledgeClass>,
    pub(super) record_kind: Option<super::RecordKind>,
    pub(super) capture: Option<Value>,
    pub(super) confidence: Option<u16>,
    pub(super) consent_id: String,
    pub(super) granted_at: i64,
    pub(super) expires_at: i64,
    pub(super) retained_until: i64,
}

/// Service-owned SQLite authority supplying metadata for a management graph walk.
/// Ordinary payload and publication readers do not allocate the management fields.
pub struct SqliteMetadataAuthority(SqliteAuthority);

impl SqliteMetadataAuthority {
    /// Select the exact scope, store generation and state size admitted by the service.
    pub fn new(
        database: &Path,
        scope: Scope,
        generation: String,
        max_bytes: usize,
    ) -> Result<Self, GraphError> {
        let mut authority = SqliteAuthority::new(database, scope, generation, max_bytes)?;
        authority.retain_metadata = true;
        Ok(Self(authority))
    }
}

/// Verified current metadata for one time and authority snapshot.
pub struct MetadataView(IndexedView<()>);

impl AuthorityView for MetadataView {
    type Payload = Value;

    fn binding(&self) -> &Binding {
        &self.0.index.binding
    }
    fn observed_at(&self) -> i64 {
        self.0.at
    }

    fn visible_memory(&self, id: &str) -> Result<Option<Memory<Value>>, GraphError> {
        let Some(memory) = self.0.visible_head(id) else {
            return Ok(None);
        };
        let m = self
            .0
            .index
            .metadata
            .get(memory.slot)
            .ok_or(GraphError::Unavailable)?;
        let mut value = json!({
            "memory_id": memory.head.memory_id, "revision": memory.head.revision,
            "visible_from": memory.head.visible_from, "visible_until": memory.head.visible_until,
            "provenance": m.provenance,
            "confidence": m.confidence.map(|score| json!({"basis_points":score, "source":m.provenance})),
            "consent": {"id":m.consent_id, "status":"active", "granted_at":m.granted_at, "expires_at":m.expires_at},
            "retained_until": m.retained_until
        });
        if m.needs_review {
            value["review_status"] = json!("needs_review");
        }
        if let Some(kind) = m.record_kind {
            value["knowledge_class"] = json!(m.knowledge_class);
            value["record_kind"] = json!(kind);
            value["capture"] = m.capture.clone().ok_or(GraphError::Unavailable)?;
        }
        Ok(Some(Memory {
            scope: self.binding().scope.clone(),
            head: memory.head.clone(),
            value,
        }))
    }

    fn contains_visible_edge(&self, edge: &Edge) -> Result<bool, GraphError> {
        Ok(self.0.visible_edge(edge))
    }
}

impl AuthorityReadPort for SqliteMetadataAuthority {
    type View<'a> = MetadataView;

    fn read_view(&self, scope: &Scope, at: i64) -> Result<MetadataView, GraphError> {
        self.0.with_verified_content(scope, at, |_, index, _, _| {
            Ok(MetadataView(IndexedView {
                index,
                at,
                content: (),
            }))
        })
    }

    fn with_read_view<'a, T>(
        &'a self,
        scope: &Scope,
        at: i64,
        read: impl FnOnce(
            &dyn AuthorityView<Payload = <Self::View<'a> as AuthorityView>::Payload>,
        ) -> Result<T, GraphError>,
    ) -> Result<T, GraphError> {
        self.0.with_verified_content(scope, at, |_, index, _, _| {
            read(&MetadataView(IndexedView {
                index,
                at,
                content: (),
            }))
        })
    }
}
