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
    pub session_note_limit: Option<std::num::NonZeroU32>,
    pub evidence: Option<evidence_catalog::PromotionCatalog>,
}

use writ_neo4j::{
    GraphError, RemovalRequest, RemovalStep, SqliteAuthorityWriter, SqliteOperationReceipt,
    VisibilityRequest,
};
use writ_policy_management_lab::memory::{Removal, RemovalPhase};

impl RecallLifecycle {
    fn writer(&self, scope: &Scope, receipt_only: bool) -> Result<SqliteAuthorityWriter> {
        if scope != &self.scope {
            return Err(Error::NotFound);
        }
        SqliteAuthorityWriter::new(
            &self.database,
            writ_neo4j::Scope {
                tenant: scope.tenant.clone(),
                project: scope.project.clone(),
            },
            self.generation.clone(),
            self.max_state_bytes,
        )
        .map(|writer| {
            let writer = match self.session_note_limit {
                Some(limit) => writer.with_session_note_limit(limit),
                None => writer,
            };
            if receipt_only {
                writer.matching_receipts_only()
            } else {
                writer
            }
        })
        .map_err(map)
    }
}

pub(crate) fn now(guard: &dyn PinnedPrincipal) -> std::result::Result<i64, GraphError> {
    if !guard.still_valid() {
        return Err(GraphError::Unauthorized);
    }
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .ok()
        .and_then(|value| i64::try_from(value.as_secs()).ok())
        .ok_or(GraphError::Unavailable)
}

pub(crate) fn map(error: GraphError) -> Error {
    match error {
        GraphError::Unauthorized => Error::Unauthorized,
        GraphError::RevisionConflict => Error::RevisionConflict,
        GraphError::IdempotencyConflict => Error::IdempotencyConflict,
        GraphError::Unavailable => Error::Unavailable,
        GraphError::Contract => Error::InvalidRequest,
    }
}

fn receipt(committed: SqliteOperationReceipt) -> Value {
    json::obj([
        ("operation_id", json::s(&committed.operation_id)),
        ("committed_revision", Value::Int(committed.binding.revision)),
        ("fingerprint", json::s(&committed.fingerprint)),
    ])
}

fn reviewed_preview(mut preview: serde_json::Value, scope: &Scope) -> Result<Value> {
    let body = preview.as_object_mut().ok_or(Error::Unavailable)?;
    body.insert("preview".into(), serde_json::Value::Bool(true));
    body.insert(
        "scope".into(),
        serde_json::json!({"tenant":scope.tenant,"project":scope.project}),
    );
    json::parse(preview.to_string().as_bytes()).map_err(|_| Error::Unavailable)
}

impl RecallLifecycle {
    fn publish_consented_record(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        request: writ_policy_management_lab::memory::ConsentedRecord,
        capture: bool,
        receipt_only: bool,
    ) -> Result<Value> {
        let writer = self.writer(scope, receipt_only)?;
        let successor = writ_neo4j::CorrectionRequest {
            memory_id: &request.memory_id,
            admission_id: &request.admission_id,
            candidate: &request.candidate,
        };
        let source = if capture {
            writer.capture_evidence(&successor)
        } else {
            writer.correction_evidence(&successor)
        }
        .map_err(map)?;
        self.evidence
            .as_ref()
            .ok_or(Error::Unavailable)?
            .with_current_references(
                evidence_catalog::Scope {
                    tenant: &scope.tenant,
                    project: &scope.project,
                },
                &source.digest,
                &evidence_catalog::Observation {
                    source_ref: source.source_id,
                    observed_at_unix_secs: source.observed_at,
                },
                &source.references,
                || {
                    if let Some(commit) = request.commit {
                        let binding = writ_neo4j::HeadBinding {
                            expected_revision: commit.expected_revision,
                            head_revision: commit.head_revision,
                            evidence_sha256: &commit.evidence_sha256,
                        };
                        let result = if capture {
                            writer.capture_memory(
                                &successor,
                                &binding,
                                &guard.principal().subject,
                                &commit.operation_id,
                                &|| now(guard),
                            )
                        } else {
                            writer.correct_memory(
                                &successor,
                                &binding,
                                &guard.principal().subject,
                                &commit.operation_id,
                                &|| now(guard),
                            )
                        };
                        result.map(receipt).map_err(map)
                    } else {
                        let at = now(guard).map_err(map)?;
                        let preview = if capture {
                            writer.preview_capture(&successor, at)
                        } else {
                            writer.preview_correction(&successor, at)
                        }
                        .map_err(map)?;
                        reviewed_preview(preview, scope)
                    }
                },
            )
            .map_err(|_| Error::Unavailable)?
    }
}

impl RecallLifecycle {
    fn visibility_action(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        request: Visibility,
        receipt_only: bool,
    ) -> Result<Value> {
        let writer = self.writer(scope, receipt_only)?;
        if let Some(commit) = request.commit {
            writer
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
                    &|| now(guard),
                )
                .map(receipt)
                .map_err(map)
        } else {
            let preview = writer
                .preview_visibility(
                    &request.memory_id,
                    request.archived,
                    now(guard).map_err(map)?,
                )
                .map_err(map)?;
            reviewed_preview(preview, scope)
        }
    }

    fn removal_action(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        request: Removal,
        receipt_only: bool,
    ) -> Result<Value> {
        let writer = self.writer(scope, receipt_only)?;
        let phase = match request.phase {
            RemovalPhase::Schedule => RemovalStep::Schedule,
            RemovalPhase::Undo => RemovalStep::Undo,
            RemovalPhase::Finalize => RemovalStep::Finalize,
        };
        if let Some(commit) = request.commit {
            writer
                .remove_memory(
                    &RemovalRequest {
                        step: phase,
                        memory_id: &request.memory_id,
                        expected_revision: commit.expected_revision,
                        head_revision: commit.head_revision,
                        evidence_sha256: &commit.evidence_sha256,
                    },
                    &guard.principal().subject,
                    &commit.operation_id,
                    &|| now(guard),
                )
                .map(receipt)
                .map_err(map)
        } else {
            let preview = writer
                .preview_removal(&request.memory_id, phase, now(guard).map_err(map)?)
                .map_err(map)?;
            reviewed_preview(preview, scope)
        }
    }
}

impl MemoryLifecycle for RecallLifecycle {
    fn receipt(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        action: writ_policy_management_lab::memory::StewardAction,
    ) -> Result<Value> {
        use writ_policy_management_lab::{memory::StewardAction, Realm, Role};
        let principal = guard.principal();
        if !guard.still_valid()
            || principal.realm != Realm::Management
            || !principal
                .grants
                .iter()
                .any(|g| g.scope == *scope && g.role == Role::MemorySteward)
        {
            return Err(Error::NotFound);
        }
        let result = match action {
            StewardAction::Visibility(req) if req.commit.is_some() => {
                self.visibility_action(scope, guard, req, true)
            }
            StewardAction::Removal(req) if req.commit.is_some() => {
                self.removal_action(scope, guard, req, true)
            }
            StewardAction::Capture(req) if req.commit.is_some() => {
                self.publish_consented_record(scope, guard, req, true, true)
            }
            StewardAction::Correction(req) if req.commit.is_some() => {
                self.publish_consented_record(scope, guard, req, false, true)
            }
            _ => Err(Error::InvalidRequest),
        }
        .map_err(|error| {
            if error == Error::Unauthorized {
                Error::NotFound
            } else {
                error
            }
        })?;
        Ok(json::obj([
            ("advisory", Value::Bool(true)),
            (
                "scope",
                json::obj([
                    ("tenant", json::s(&scope.tenant)),
                    ("project", json::s(&scope.project)),
                ]),
            ),
            ("receipt", result),
        ]))
    }
    fn visibility(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        request: Visibility,
    ) -> Result<Value> {
        self.visibility_action(scope, guard, request, false)
    }
    fn removal(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        request: Removal,
    ) -> Result<Value> {
        self.removal_action(scope, guard, request, false)
    }
    fn capture(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        request: writ_policy_management_lab::memory::ConsentedRecord,
    ) -> Result<Value> {
        self.publish_consented_record(scope, guard, request, true, false)
    }
    fn correction(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        request: writ_policy_management_lab::memory::Correction,
    ) -> Result<Value> {
        self.publish_consented_record(scope, guard, request, false, false)
    }
}
