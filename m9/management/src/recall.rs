//! The management adapter for the service-selected Recall authority.
use std::path::PathBuf;
use writ_kernel::json::{self, Value};
use writ_policy_management_lab::{
    memory::{MemoryLifecycle, Visibility},
    Error, PinnedPrincipal, Result, Scope,
};

pub struct RecallLifecycle {
    pub database: PathBuf,
    pub scope: Scope,
    pub generation: String,
    pub max_state_bytes: usize,
}

impl MemoryLifecycle for RecallLifecycle {
    fn visibility(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        request: Visibility,
    ) -> Result<Value> {
        use writ_neo4j::{GraphError, SqliteAuthorityWriter, VisibilityRequest};
        if scope != &self.scope {
            return Err(Error::NotFound);
        }
        let writer = SqliteAuthorityWriter::new(
            &self.database,
            writ_neo4j::Scope {
                tenant: scope.tenant.clone(),
                project: scope.project.clone(),
            },
            self.generation.clone(),
            self.max_state_bytes,
        )
        .map_err(|_| Error::Unavailable)?;
        let current_time = || {
            if !guard.still_valid() {
                return Err(GraphError::Unauthorized);
            }
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .ok()
                .and_then(|value| i64::try_from(value.as_secs()).ok())
                .ok_or(GraphError::Unavailable)
        };
        let map = |error| match error {
            GraphError::Unauthorized => Error::Unauthorized,
            GraphError::RevisionConflict => Error::RevisionConflict,
            GraphError::IdempotencyConflict => Error::IdempotencyConflict,
            GraphError::Unavailable => Error::Unavailable,
            GraphError::Contract => Error::InvalidRequest,
        };
        if let Some(commit) = request.commit {
            let committed = writer
                .set_visibility(
                    &VisibilityRequest {
                        memory_id: &request.memory_id,
                        expected_revision: commit.expected_revision,
                        head_revision: commit.head_revision,
                        evidence_sha256: &commit.evidence_sha256,
                        archived: request.archived,
                    },
                    &guard.principal().subject,
                    &commit.operation_id,
                    &current_time,
                )
                .map_err(map)?;
            Ok(json::obj([
                ("operation_id", json::s(&committed.operation_id)),
                ("committed_revision", Value::Int(committed.binding.revision)),
                ("fingerprint", json::s(&committed.fingerprint)),
            ]))
        } else {
            let preview = writer
                .preview_visibility(
                    &request.memory_id,
                    request.archived,
                    current_time().map_err(map)?,
                )
                .map_err(map)?;
            json::parse(preview.to_string().as_bytes()).map_err(|_| Error::Unavailable)
        }
    }
}
