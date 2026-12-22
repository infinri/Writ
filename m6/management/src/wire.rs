use crate::memory::StewardAction;
use writ_kernel::{
    ids::{is_digest, is_id, is_name},
    json::{self, Map, Value},
};
use writ_policy_publication_lab::Publication;

use crate::{
    valid_label, Authenticator, Change, ContractOperation, DraftRef, Error, EvaluatorOperation,
    Mutation, PackOperation, PublicationRequest, Receipt, Result, Scope, Service, Store, Version,
    WaiverOperation, MAX_CANDIDATE, MAX_REQUEST,
};

pub const API_VERSION: &str = "/manage/v1";
const MAX_HISTORY: i64 = 50;
const MAX_CORPUS: usize = 16;
const MAX_PUBLICATION_VERSION: i64 = 999_999_999;
const MAX_PRESENTATION: usize = 512;

pub struct RequestV1 {
    pub(crate) scope: Scope,
    pub(crate) operation: Operation,
    pub(crate) binding: Vec<u8>,
}

pub(crate) enum Operation {
    ComponentHealth,
    SecurityPosture(String, i64, Option<String>),
    Diagnostics,
    AdapterCoverage(String, i64, Option<String>),
    Metrics {
        window: i64,
    },
    Warnings {
        class: Option<String>,
        after: Option<String>,
        snapshot: Option<String>,
    },
    ApprovalChannel,
    Search {
        term: String,
        limit: usize,
    },
    KnowledgeLifecycle(crate::knowledge::SourceRequest),
    InstallationLogging(crate::settings::LoggingRequest),
    KnowledgeHealth(crate::knowledge::SourceRequest),
    DoctrineEdges(String, String, usize),
    KnowledgeProvenance(crate::knowledge::ProvenancePage),
    KnowledgeImport(crate::knowledge::ImportRequest),
    KnowledgeMetadata(crate::knowledge::MetadataRequest),
    KnowledgeBrowse(crate::knowledge::Browse),
    KnowledgeSearch(String),
    KnowledgeInspect(String, crate::knowledge::Browse),
    Memory(crate::memory::MemoryRead),
    MemoryGraph(crate::memory::Neighborhood),
    MemoryReceipt(StewardAction),
    MemoryVisibility(crate::memory::Visibility),
    MemoryRemoval(crate::memory::Removal),
    MemoryCorrection(crate::memory::Correction),
    MemoryCapture(crate::memory::ConsentedRecord),
    Publication(PublicationRequest),
    Evaluator(EvaluatorOperation, Map),
    Contract(ContractOperation, Map),
    CredentialMetadata,
    GrantHistory {
        after: i64,
        through: Option<i64>,
    },
    Audit(crate::audit::AuditOperation, Map),
    Pack(PackOperation, Map),
    Waiver(WaiverOperation, Map),
    Mutation(Mutation),
    Get(DraftRef),
    History {
        id: String,
        after: i64,
        limit: usize,
    },
    Validate(DraftRef),
    Simulate {
        draft: DraftRef,
        corpus: Value,
    },
    CompareActive(DraftRef, Value),
    CompareRecorded(DraftRef, Value),
    Compare {
        before: DraftRef,
        after: DraftRef,
        corpus: Value,
    },
}

#[derive(Debug, PartialEq, Eq)]
pub enum ResponseV1 {
    Mutation(Receipt),
    Version(Version),
    History {
        versions: Vec<Version>,
        next: Option<i64>,
    },
    Validation(Value),
    Simulation(Value),
    Comparison(Value),
    Publication(Value),
    Evaluator(Value),
    Contract(Value),
    Metadata(Value),
    Audit(Value),
    Pack(Value),
    Waiver(Value),
}

#[derive(Clone, Copy)]
struct Diagnostic {
    code: Error,
    pointer: &'static str,
}

type DecodeResult<T> = std::result::Result<T, Diagnostic>;

fn invalid(pointer: &'static str) -> Diagnostic {
    Diagnostic {
        code: Error::InvalidRequest,
        pointer,
    }
}

impl RequestV1 {
    /// Scope of a read-only signed registry operation.
    pub fn publication_inspection_scope(&self) -> Option<&Scope> {
        (self.reads_policy_lifecycle()
            || self.compares_publication()
            || matches!(
                self.operation,
                Operation::Publication(PublicationRequest::History { .. })
            ))
        .then_some(&self.scope)
    }

    pub fn uses_publication_owner(&self) -> bool {
        matches!(self.operation, Operation::Publication(..)) || self.compares_publication()
    }

    pub fn evaluator_operation(&self) -> Option<EvaluatorOperation> {
        match self.operation {
            Operation::Evaluator(op, _) => Some(op),
            _ => None,
        }
    }

    pub fn waiver_operation(&self) -> Option<WaiverOperation> {
        match self.operation {
            Operation::Waiver(op, _) => Some(op),
            _ => None,
        }
    }

    pub fn reads_policy_lifecycle(&self) -> bool {
        matches!(
            self.operation,
            Operation::Publication(PublicationRequest::Lifecycle { .. })
        )
    }

    pub(crate) fn is_observation(&self) -> bool {
        match &self.operation {
            Operation::KnowledgeLifecycle(op) => {
                op.preview
                    || matches!(
                        op.operation.as_str(),
                        "knowledge.source.inspect"
                            | "knowledge.source.delete_impact"
                            | "knowledge.source.deletion_audit"
                            | "knowledge.source.erasure_readback"
                            | "knowledge.reindex.status"
                    )
            }
            Operation::InstallationLogging(request) => request
                .change
                .as_ref()
                .is_none_or(|change| change.confirmation.is_none()),
            Operation::KnowledgeHealth(request) => {
                request.preview || request.operation == "knowledge.health"
            }
            Operation::KnowledgeImport(request) => {
                request.preview
                    || matches!(
                        request.operation.as_str(),
                        "knowledge.import.status" | "knowledge.refresh.status"
                    )
            }
            Operation::KnowledgeMetadata(crate::knowledge::MetadataRequest::Edit(request)) => {
                request.preview
            }
            Operation::MemoryVisibility(request) => request.commit.is_none(),
            Operation::MemoryRemoval(request) => request.commit.is_none(),
            Operation::MemoryCorrection(request) | Operation::MemoryCapture(request) => {
                request.commit.is_none()
            }
            Operation::Mutation(change) => change.preview,
            Operation::Publication(op) => !matches!(
                op,
                PublicationRequest::Publish { .. }
                    | PublicationRequest::Rollback { .. }
                    | PublicationRequest::Retire { .. }
                    | PublicationRequest::OptionalRemoval {
                        approval: Some(_),
                        ..
                    }
            ),
            Operation::Evaluator(op, _) => {
                !matches!(op, EvaluatorOperation::Publish | EvaluatorOperation::Revoke)
            }
            Operation::Waiver(op, _) => matches!(
                op,
                WaiverOperation::Inspect | WaiverOperation::Validate | WaiverOperation::Recover
            ),
            Operation::Contract(op, _) => !matches!(
                op,
                ContractOperation::Create
                    | ContractOperation::Publish
                    | ContractOperation::Deprecate
                    | ContractOperation::Retire
            ),
            Operation::Pack(op, _) => op.read_only(),
            _ => true,
        }
    }

    pub fn compares_recorded(&self) -> bool {
        matches!(self.operation, Operation::CompareRecorded(..))
    }

    pub fn compares_publication(&self) -> bool {
        matches!(
            self.operation,
            Operation::CompareActive(..) | Operation::CompareRecorded(..)
        )
    }

    pub fn manages_installation_logging(&self) -> bool {
        matches!(self.operation, Operation::InstallationLogging(_))
    }
    pub fn reads_audit_events(&self) -> bool {
        matches!(self.operation, Operation::Audit(..))
    }

    pub fn reads_credential_metadata(&self) -> bool {
        matches!(self.operation, Operation::CredentialMetadata)
    }

    pub fn reads_grant_history(&self) -> bool {
        matches!(self.operation, Operation::GrantHistory { .. })
    }

    /// Select a read-only presentation only from a fully decoded operation.
    pub fn advisory_view(&self) -> Option<(&Scope, &'static str)> {
        let operation = match &self.operation {
            Operation::Mutation(op) if op.preview => "draft.preview",
            Operation::Get(_) => "draft.version",
            Operation::Contract(ContractOperation::Create, fields)
                if fields.get("preview").and_then(Value::as_bool) == Some(true) =>
            {
                "contracts.create-preview"
            }
            Operation::Contract(ContractOperation::Preview, _) => "contracts.preview",
            Operation::Contract(ContractOperation::Recover, _) => "contracts.recover",
            Operation::Contract(ContractOperation::Browse, _) => "contracts.browse",
            Operation::Contract(ContractOperation::Inspect, _) => "contracts.inspect",
            Operation::Contract(ContractOperation::ValidateSchema, _) => {
                "contracts.validate-schema"
            }
            Operation::Contract(ContractOperation::ValidateExample, _) => {
                "contracts.validate-example"
            }
            Operation::Pack(PackOperation::Inspect, _) => "packs.inspect",
            Operation::Pack(PackOperation::History, _) => "packs.history",
            Operation::ComponentHealth => "control.health",
            Operation::SecurityPosture(..) => "control.posture",
            Operation::Diagnostics => "control.diagnostics",
            Operation::AdapterCoverage(..) => "integration.coverage",
            Operation::Metrics { .. } => "control.metrics",
            Operation::Warnings { .. } => "control.warnings",
            Operation::ApprovalChannel => "approval.channel",
            Operation::Search { .. } => "control.search",
            Operation::CredentialMetadata => "identity.credential",
            Operation::GrantHistory { .. } => "identity.grant-history",
            Operation::History { .. } => "draft.history",
            Operation::Validate(_) => "draft.validate",
            Operation::Simulate { .. } => "draft.simulate",
            Operation::Compare { .. } => "draft.compare",
            Operation::Audit(kind, _) => match kind {
                crate::audit::AuditOperation::Search => "audit.search",
                crate::audit::AuditOperation::Export => "audit.export",
                crate::audit::AuditOperation::Verify => "audit.verify",
                crate::audit::AuditOperation::Timeline => "audit.timeline",
                crate::audit::AuditOperation::Explain => "audit.explain",
                crate::audit::AuditOperation::Transition => "audit.transition",
                crate::audit::AuditOperation::TransitionAttempt => "audit.transition_attempt",
            },
            Operation::KnowledgeLifecycle(op)
                if op.operation == "knowledge.source.erasure_readback" =>
            {
                "knowledge.source.erasure_readback"
            }
            Operation::KnowledgeLifecycle(op)
                if op.operation == "knowledge.source.deletion_audit" =>
            {
                "knowledge.source.deletion_audit"
            }
            Operation::KnowledgeLifecycle(op)
                if op.operation == "knowledge.source.delete_impact" =>
            {
                "knowledge.source.delete_impact"
            }
            Operation::KnowledgeLifecycle(op) if op.operation == "knowledge.source.inspect" => {
                "knowledge.source.inspect"
            }
            Operation::KnowledgeLifecycle(op) if op.operation == "knowledge.reindex.status" => {
                "knowledge.reindex.status"
            }
            Operation::KnowledgeLifecycle(op)
                if op.preview
                    && matches!(
                        op.operation.as_str(),
                        "knowledge.source.schedule_delete" | "knowledge.source.undo_delete"
                    ) =>
            {
                "knowledge.source.deletion_preview"
            }
            Operation::KnowledgeLifecycle(op) if op.preview => "knowledge.source.preview",
            Operation::InstallationLogging(request)
                if request
                    .change
                    .as_ref()
                    .is_none_or(|change| change.confirmation.is_none()) =>
            {
                "admin.logging"
            }
            Operation::KnowledgeHealth(op) if op.operation == "knowledge.health" => {
                "knowledge.health"
            }
            Operation::KnowledgeHealth(op) if op.preview => "knowledge.conflict.preview",
            Operation::KnowledgeImport(op)
                if matches!(
                    op.operation.as_str(),
                    "knowledge.import.status" | "knowledge.refresh.status"
                ) =>
            {
                "knowledge.import.status"
            }
            Operation::KnowledgeImport(op) if op.preview => "knowledge.import.preview",
            Operation::KnowledgeMetadata(crate::knowledge::MetadataRequest::Inspect(_)) => {
                "knowledge.metadata.inspect"
            }
            Operation::KnowledgeMetadata(crate::knowledge::MetadataRequest::Edit(op))
                if op.preview =>
            {
                "knowledge.metadata.edit"
            }
            Operation::DoctrineEdges(..) => "knowledge.doctrine.edges",
            Operation::KnowledgeProvenance(_) => "knowledge.provenance",
            Operation::KnowledgeBrowse(_) => "knowledge.browse",
            Operation::KnowledgeInspect(..) => "knowledge.inspect",
            Operation::KnowledgeSearch(_) => "knowledge.search",
            Operation::Memory(crate::memory::MemoryRead::Inspect(_)) => "memory.inspect",
            Operation::Memory(crate::memory::MemoryRead::List { .. }) => "memory.list",
            Operation::MemoryGraph(_) => "memory.graph",
            Operation::MemoryReceipt(_) => "memory.receipt",
            Operation::MemoryVisibility(action) if action.commit.is_none() => {
                if action.archived {
                    "memory.archive"
                } else {
                    "memory.restore"
                }
            }
            Operation::MemoryRemoval(action) if action.commit.is_none() => match action.phase {
                crate::memory::RemovalPhase::Schedule => "memory.delete",
                crate::memory::RemovalPhase::Undo => "memory.undo_delete",
                crate::memory::RemovalPhase::Finalize => "memory.finalize_delete",
            },
            Operation::MemoryCorrection(action) if action.commit.is_none() => "memory.correct",
            Operation::MemoryCapture(action) if action.commit.is_none() => "memory.capture",
            _ => return None,
        };
        Some((&self.scope, operation))
    }

    pub fn reads_source_deletion_impact(&self) -> bool {
        matches!(&self.operation, Operation::KnowledgeLifecycle(req) if matches!(req.operation.as_str(), "knowledge.source.delete_impact" | "knowledge.source.purge" | "knowledge.source.schedule_delete" | "knowledge.source.erasure_readback"))
    }

    pub fn manages_knowledge_lifecycle(&self) -> bool {
        matches!(self.operation, Operation::KnowledgeLifecycle(_))
    }

    pub fn manages_knowledge_health(&self) -> bool {
        matches!(self.operation, Operation::KnowledgeHealth(_))
    }

    pub fn manages_import(&self) -> bool {
        matches!(self.operation, Operation::KnowledgeImport(_))
    }

    pub fn manages_source_metadata(&self) -> bool {
        matches!(self.operation, Operation::KnowledgeMetadata(_))
    }

    pub fn reads_knowledge(&self) -> bool {
        matches!(
            self.operation,
            Operation::DoctrineEdges(..)
                | Operation::KnowledgeProvenance(_)
                | Operation::KnowledgeSearch(_)
                | Operation::KnowledgeInspect(..)
                | Operation::KnowledgeBrowse(_)
        )
    }

    pub fn reads_memory_graph(&self) -> bool {
        matches!(self.operation, Operation::MemoryGraph(_))
    }

    pub fn corrects_memory(&self) -> bool {
        matches!(self.operation, Operation::MemoryCorrection(_))
    }

    pub fn requires_memory_evidence(&self) -> bool {
        matches!(
            self.operation,
            Operation::MemoryCapture(_)
                | Operation::MemoryCorrection(_)
                | Operation::MemoryReceipt(
                    StewardAction::Capture(_) | StewardAction::Correction(_)
                )
        )
    }

    pub fn reads_memory(&self) -> bool {
        matches!(
            self.operation,
            Operation::Memory(_)
                | Operation::MemoryGraph(_)
                | Operation::MemoryReceipt(_)
                | Operation::MemoryVisibility(_)
                | Operation::MemoryRemoval(_)
                | Operation::MemoryCapture(_)
                | Operation::MemoryCorrection(_)
        )
    }

    pub fn manages_packs(&self) -> bool {
        matches!(self.operation, Operation::Pack(..))
    }

    pub fn manages_contracts(&self) -> bool {
        matches!(self.operation, Operation::Contract(..))
    }

    pub fn manages_local_drafts(&self) -> bool {
        matches!(
            self.operation,
            Operation::Mutation(_)
                | Operation::Get(_)
                | Operation::History { .. }
                | Operation::Validate(_)
                | Operation::Simulate { .. }
                | Operation::Compare { .. }
        )
    }

    pub fn commits_draft(&self) -> bool {
        matches!(&self.operation, Operation::Mutation(op) if !op.preview)
    }

    pub fn reads_draft_metadata(&self) -> bool {
        matches!(
            self.operation,
            Operation::CredentialMetadata
                | Operation::Audit(..)
                | Operation::Get(_)
                | Operation::History { .. }
        )
    }

    /// Decode the strict versioned envelope and operation fields.
    pub fn parse(input: &[u8]) -> Result<Self> {
        Self::decode(input).map_err(|diagnostic| diagnostic.code)
    }

    fn decode(input: &[u8]) -> DecodeResult<Self> {
        if input.len() > MAX_REQUEST {
            return Err(Diagnostic {
                code: Error::LimitExceeded,
                pointer: "",
            });
        }
        let value = json::parse(input).map_err(|_| invalid(""))?;
        let mut fields = object(value, "")?;
        if fields.remove("version") != Some(json::s(API_VERSION)) {
            return Err(invalid("/version"));
        }
        let mut scope_fields = object(take(&mut fields, "scope", "/scope")?, "/scope")?;
        let scope = Scope {
            tenant: label(&mut scope_fields, "tenant", "/scope/tenant")?,
            project: label(&mut scope_fields, "project", "/scope/project")?,
        };
        empty(&scope_fields, "/scope")?;
        let operation = label(&mut fields, "operation", "/operation")?;
        let binding = if matches!(operation.as_str(), "create" | "edit" | "clone") {
            // The strict canonical JSON domain binds every field, including operation and scope.
            let value = json::parse(input).map_err(|_| invalid(""))?;
            json::canonical(&value)
                .map_err(|_| invalid(""))?
                .into_bytes()
        } else {
            Vec::new()
        };
        let operation = match operation.as_str() {
            "control.health" => Operation::ComponentHealth,
            "control.posture" => {
                let installation = label(&mut fields, "installation", "/installation")?;
                let offset = if fields.contains_key("offset") {
                    integer(&mut fields, "offset", "/offset", 0, 1048576)?
                } else {
                    0
                };
                let snapshot = fields
                    .remove("snapshot")
                    .map(|v| {
                        v.as_str()
                            .filter(|s| is_digest(s))
                            .map(str::to_owned)
                            .ok_or(invalid("/snapshot"))
                    })
                    .transpose()?;
                if offset > 0 && snapshot.is_none() {
                    return Err(invalid("/snapshot"));
                }
                Operation::SecurityPosture(installation, offset, snapshot)
            }
            "control.diagnostics" => Operation::Diagnostics,
            "integration.coverage" => {
                let adapter = label(&mut fields, "adapter", "/adapter")?;
                let cursor = fields
                    .remove("after")
                    .map_or(Some(0), |v| v.as_int())
                    .filter(|v| (0..1024).contains(v))
                    .ok_or(invalid("/after"))?;
                let snapshot = fields
                    .remove("snapshot")
                    .map(|v| {
                        v.as_str()
                            .filter(|s| writ_kernel::ids::is_digest(s))
                            .map(str::to_owned)
                            .ok_or(invalid("/snapshot"))
                    })
                    .transpose()?;
                if cursor > 0 && snapshot.is_none() {
                    return Err(invalid("/snapshot"));
                }
                Operation::AdapterCoverage(adapter, cursor, snapshot)
            }
            "control.metrics" => {
                let window = match fields.remove("window").as_ref().and_then(Value::as_str) {
                    Some("1h") => 3600,
                    Some("24h") => 86400,
                    Some("7d") => 604800,
                    _ => return Err(invalid("/window")),
                };
                Operation::Metrics { window }
            }
            "control.warnings" => {
                let class = fields
                    .remove("class")
                    .map(|v| match v.as_str() {
                        Some(
                            c @ ("pending_approval"
                            | "expiring_key"
                            | "stale_index"
                            | "unknown_effect"
                            | "unverified_integration"),
                        ) => Ok(c.to_owned()),
                        _ => Err(invalid("/class")),
                    })
                    .transpose()?;
                let after = fields
                    .remove("after")
                    .map(|v| {
                        v.as_str()
                            .filter(|s| valid_label(s) || writ_kernel::ids::is_digest(s))
                            .map(str::to_owned)
                            .ok_or_else(|| invalid("/after"))
                    })
                    .transpose()?;
                let snapshot = fields
                    .remove("snapshot")
                    .map(|v| {
                        v.as_str()
                            .filter(|s| writ_kernel::ids::is_digest(s))
                            .map(str::to_owned)
                            .ok_or_else(|| invalid("/snapshot"))
                    })
                    .transpose()?;
                if (after.is_some() && snapshot.is_none())
                    || (snapshot.is_some() && class.is_none())
                {
                    return Err(invalid("/snapshot"));
                }
                Operation::Warnings {
                    class,
                    after,
                    snapshot,
                }
            }
            "approval.channel" => Operation::ApprovalChannel,
            "control.search" => {
                let term = take(&mut fields, "query", "/query")?;
                let term = term
                    .as_str()
                    .filter(|s| {
                        !s.trim().is_empty() && s.len() <= 128 && !s.chars().any(char::is_control)
                    })
                    .ok_or_else(|| invalid("/query"))?
                    .to_owned();
                let limit = if fields.contains_key("limit") {
                    integer(&mut fields, "limit", "/limit", 1, 50)? as usize
                } else {
                    7
                };
                Operation::Search { term, limit }
            }
            "admin.logging.inspect" | "admin.logging.configure" => {
                let installation = label(&mut fields, "installation", "/installation")?;
                let component = label(&mut fields, "component", "/component")?;
                if !matches!(
                    component.as_str(),
                    "knowledge" | "recall" | "access-review" | "settings"
                ) {
                    return Err(invalid("/component"));
                }
                let change = if operation == "admin.logging.configure" {
                    let level = label(&mut fields, "level", "/level")?;
                    let sink = label(&mut fields, "sink", "/sink")?;
                    if !matches!(level.as_str(), "error" | "info") {
                        return Err(invalid("/level"));
                    }
                    if !matches!(sink.as_str(), "stderr" | "local-journal") {
                        return Err(invalid("/sink"));
                    }
                    let expected_revision = integer(
                        &mut fields,
                        "expected_revision",
                        "/expected_revision",
                        0,
                        json::MAX_SAFE_INTEGER,
                    )?;
                    let preview = take(&mut fields, "preview", "/preview")?
                        .as_bool()
                        .ok_or_else(|| invalid("/preview"))?;
                    let confirmation = if preview {
                        None
                    } else {
                        let value = take(&mut fields, "preview_digest", "/preview_digest")?;
                        let digest = value
                            .as_str()
                            .filter(|s| writ_kernel::ids::is_digest(s))
                            .ok_or_else(|| invalid("/preview_digest"))?
                            .to_owned();
                        Some((
                            digest,
                            label(&mut fields, "idempotency_key", "/idempotency_key")?,
                        ))
                    };
                    Some(crate::settings::LoggingChange {
                        level,
                        sink,
                        expected_revision,
                        confirmation,
                    })
                } else {
                    None
                };
                Operation::InstallationLogging(crate::settings::LoggingRequest {
                    installation,
                    component,
                    change,
                })
            }
            "create" | "edit" | "clone" => decode_mutation(&mut fields, &operation)?,
            "get" => Operation::Get(reference(&mut fields, "draft", "/draft")?),
            "history" => Operation::History {
                id: label(&mut fields, "id", "/id")?,
                after: integer(&mut fields, "after", "/after", 0, json::MAX_SAFE_INTEGER)?,
                limit: integer(&mut fields, "limit", "/limit", 1, MAX_HISTORY)? as usize,
            },
            "validate" => Operation::Validate(reference(&mut fields, "draft", "/draft")?),
            "simulate" => Operation::Simulate {
                draft: reference(&mut fields, "draft", "/draft")?,
                corpus: corpus(&mut fields)?,
            },
            "compare_active" => Operation::CompareActive(
                reference(&mut fields, "draft", "/draft")?,
                corpus(&mut fields)?,
            ),
            "compare_recorded" => Operation::CompareRecorded(
                reference(&mut fields, "draft", "/draft")?,
                take(&mut fields, "record_ids", "/record_ids")?,
            ),
            "compare" => Operation::Compare {
                before: reference(&mut fields, "before", "/before")?,
                after: reference(&mut fields, "after", "/after")?,
                corpus: corpus(&mut fields)?,
            },
            "preview_publish"
            | "preview_rollback"
            | "preview_retire"
            | "preview_deactivate"
            | "publish"
            | "rollback"
            | "retire"
            | "deactivate"
            | "policy.lifecycle.inspect"
            | "publication_history" => {
                Operation::Publication(decode_publication(&mut fields, &operation)?)
            }
            "evaluator_inspect" => {
                Operation::Evaluator(EvaluatorOperation::Inspect, std::mem::take(&mut fields))
            }
            "evaluator_preview_publish" => Operation::Evaluator(
                EvaluatorOperation::PreviewPublish,
                std::mem::take(&mut fields),
            ),
            "evaluator_preview_revoke" => Operation::Evaluator(
                EvaluatorOperation::PreviewRevoke,
                std::mem::take(&mut fields),
            ),
            "evaluator_publish" => {
                Operation::Evaluator(EvaluatorOperation::Publish, std::mem::take(&mut fields))
            }
            "evaluator_revoke" => {
                Operation::Evaluator(EvaluatorOperation::Revoke, std::mem::take(&mut fields))
            }
            "evaluator_recover" => {
                Operation::Evaluator(EvaluatorOperation::Recover, std::mem::take(&mut fields))
            }
            "waiver_request" => {
                Operation::Waiver(WaiverOperation::Request, std::mem::take(&mut fields))
            }
            "waiver_begin" => {
                Operation::Waiver(WaiverOperation::Begin, std::mem::take(&mut fields))
            }
            "waiver_finish" => {
                Operation::Waiver(WaiverOperation::Finish, std::mem::take(&mut fields))
            }
            "waiver_inspect" => {
                Operation::Waiver(WaiverOperation::Inspect, std::mem::take(&mut fields))
            }
            "waiver_validate" => {
                Operation::Waiver(WaiverOperation::Validate, std::mem::take(&mut fields))
            }
            "waiver_recover" => {
                Operation::Waiver(WaiverOperation::Recover, std::mem::take(&mut fields))
            }
            "contracts.browse" => contract_operation(ContractOperation::Browse, &mut fields)?,
            "contracts.inspect" => contract_operation(ContractOperation::Inspect, &mut fields)?,
            "contracts.validate-schema" => {
                contract_operation(ContractOperation::ValidateSchema, &mut fields)?
            }
            "contracts.validate-example" => {
                contract_operation(ContractOperation::ValidateExample, &mut fields)?
            }
            "contracts.create" => contract_operation(ContractOperation::Create, &mut fields)?,
            "contracts.preview" => contract_operation(ContractOperation::Preview, &mut fields)?,
            "contracts.publish" => contract_operation(ContractOperation::Publish, &mut fields)?,
            "contracts.deprecate" => contract_operation(ContractOperation::Deprecate, &mut fields)?,
            "contracts.retire" => contract_operation(ContractOperation::Retire, &mut fields)?,
            "contracts.recover" => contract_operation(ContractOperation::Recover, &mut fields)?,
            "packs.run" => pack_operation(PackOperation::Run, &mut fields)?,
            "packs.result" => pack_operation(PackOperation::Result, &mut fields)?,
            "packs.install" => pack_operation(PackOperation::Install, &mut fields)?,
            "packs.verify" => pack_operation(PackOperation::Verify, &mut fields)?,
            "memory.archive"
            | "memory.restore"
            | "memory.delete"
            | "memory.undo_delete"
            | "memory.finalize_delete"
            | "memory.correct"
            | "memory.capture"
            | "memory.receipt" => {
                let reading = operation == "memory.receipt";
                let operation = if reading {
                    label(&mut fields, "action", "/action")?
                } else {
                    operation
                };
                let (verb, removal) = match operation.as_str() {
                    "memory.correct" => ("correct", None),
                    "memory.capture" => ("capture", None),
                    "memory.delete" => ("delete", Some(crate::memory::RemovalPhase::Schedule)),
                    "memory.undo_delete" => {
                        ("undo delete", Some(crate::memory::RemovalPhase::Undo))
                    }
                    "memory.finalize_delete" => (
                        "permanently delete",
                        Some(crate::memory::RemovalPhase::Finalize),
                    ),
                    "memory.archive" => ("archive", None),
                    "memory.restore" => ("restore", None),
                    _ => return Err(invalid("/action")),
                };
                let memory_id = memory_identifier(&mut fields, "memory_id", "/memory_id")?;
                let preview = take(&mut fields, "preview", "/preview")?
                    .as_bool()
                    .ok_or_else(|| invalid("/preview"))?;
                if reading && preview {
                    return Err(invalid("/preview"));
                }
                let commit = if preview {
                    None
                } else {
                    if take(&mut fields, "confirmation", "/confirmation")?
                        != json::s(&format!("{verb} {memory_id}"))
                    {
                        return Err(invalid("/confirmation"));
                    }
                    let evidence = take(&mut fields, "evidence_sha256", "/evidence_sha256")?;
                    let digest = evidence
                        .as_str()
                        .filter(|s| is_digest(s))
                        .ok_or_else(|| invalid("/evidence_sha256"))?;
                    Some(crate::memory::VisibilityCommit {
                        expected_revision: integer(
                            &mut fields,
                            "expected_revision",
                            "/expected_revision",
                            0,
                            json::MAX_SAFE_INTEGER,
                        )?,
                        head_revision: integer(
                            &mut fields,
                            "head_revision",
                            "/head_revision",
                            if operation == "memory.capture" { 0 } else { 1 },
                            json::MAX_SAFE_INTEGER,
                        )?,
                        evidence_sha256: digest.to_owned(),
                        operation_id: memory_identifier(
                            &mut fields,
                            "idempotency_key",
                            "/idempotency_key",
                        )?,
                    })
                };
                if matches!(operation.as_str(), "memory.correct" | "memory.capture") {
                    let capture = operation == "memory.capture";
                    let admission_id =
                        memory_identifier(&mut fields, "admission_id", "/admission_id")?;
                    let (key, pointer) = if capture {
                        ("record", "/record")
                    } else {
                        ("successor", "/successor")
                    };
                    let candidate = take(&mut fields, key, pointer)?;
                    if candidate.as_obj().is_none() {
                        return Err(invalid(pointer));
                    }
                    let record = crate::memory::ConsentedRecord {
                        memory_id,
                        admission_id,
                        candidate: candidate.to_json_text(),
                        commit,
                    };
                    match (reading, capture) {
                        (true, true) => Operation::MemoryReceipt(StewardAction::Capture(record)),
                        (true, false) => {
                            Operation::MemoryReceipt(StewardAction::Correction(record))
                        }
                        (false, true) => Operation::MemoryCapture(record),
                        (false, false) => Operation::MemoryCorrection(record),
                    }
                } else if let Some(phase) = removal {
                    let action = crate::memory::Removal {
                        memory_id,
                        phase,
                        commit,
                    };
                    if reading {
                        Operation::MemoryReceipt(StewardAction::Removal(action))
                    } else {
                        Operation::MemoryRemoval(action)
                    }
                } else {
                    let action = crate::memory::Visibility {
                        memory_id,
                        archived: verb == "archive",
                        commit,
                    };
                    if reading {
                        Operation::MemoryReceipt(StewardAction::Visibility(action))
                    } else {
                        Operation::MemoryVisibility(action)
                    }
                }
            }
            "memory.graph" => {
                let origin = memory_identifier(&mut fields, "memory_id", "/memory_id")?;
                let depth = if fields.contains_key("depth") {
                    integer(&mut fields, "depth", "/depth", 0, 200)?
                } else {
                    2
                };
                let nodes = if fields.contains_key("limit") {
                    integer(&mut fields, "limit", "/limit", 1, 200)?
                } else {
                    200
                };
                Operation::MemoryGraph(crate::memory::Neighborhood {
                    origin,
                    depth: depth as usize,
                    nodes: nodes as usize,
                })
            }
            "memory.inspect" => Operation::Memory(crate::memory::MemoryRead::Inspect(
                memory_identifier(&mut fields, "memory_id", "/memory_id")?,
            )),
            "memory.list" => {
                let limit = integer(&mut fields, "limit", "/limit", 1, 200)?;
                let cursor = if fields.contains_key("after") {
                    Some((
                        memory_identifier(&mut fields, "after", "/after")?,
                        integer(
                            &mut fields,
                            "expected_revision",
                            "/expected_revision",
                            0,
                            json::MAX_SAFE_INTEGER,
                        )?,
                    ))
                } else {
                    None
                };
                Operation::Memory(crate::memory::MemoryRead::List {
                    limit,
                    cursor,
                    query: None,
                })
            }
            "knowledge.source.inspect"
            | "knowledge.source.delete_impact"
            | "knowledge.source.deletion_audit"
            | "knowledge.source.erasure_readback"
            | "knowledge.source.purge"
            | "knowledge.source.schedule_delete"
            | "knowledge.source.undo_delete"
            | "knowledge.source.archive"
            | "knowledge.source.restore"
            | "knowledge.source.reindex"
            | "knowledge.reindex.run"
            | "knowledge.reindex.status"
            | "knowledge.reindex.cancel" => {
                let preview = if matches!(
                    operation.as_str(),
                    "knowledge.source.inspect"
                        | "knowledge.source.delete_impact"
                        | "knowledge.source.deletion_audit"
                        | "knowledge.source.erasure_readback"
                        | "knowledge.reindex.status"
                ) {
                    false
                } else {
                    take(&mut fields, "preview", "/preview")?
                        .as_bool()
                        .ok_or_else(|| invalid("/preview"))?
                };
                Operation::KnowledgeLifecycle(crate::knowledge::SourceRequest {
                    operation,
                    fields: std::mem::take(&mut fields),
                    preview,
                })
            }
            "knowledge.health" | "knowledge.conflict.open" | "knowledge.conflict.resolve" => {
                let preview = if operation == "knowledge.health" {
                    false
                } else {
                    take(&mut fields, "preview", "/preview")?
                        .as_bool()
                        .ok_or_else(|| invalid("/preview"))?
                };
                Operation::KnowledgeHealth(crate::knowledge::SourceRequest {
                    operation,
                    fields: std::mem::take(&mut fields),
                    preview,
                })
            }
            "knowledge.import.start"
            | "knowledge.import.upload"
            | "knowledge.import.cancel"
            | "knowledge.import.finish"
            | "knowledge.import.status"
            | "knowledge.refresh.start"
            | "knowledge.refresh.upload"
            | "knowledge.refresh.finish"
            | "knowledge.refresh.cancel"
            | "knowledge.refresh.status" => {
                let preview = if matches!(
                    operation.as_str(),
                    "knowledge.import.status" | "knowledge.refresh.status"
                ) {
                    false
                } else {
                    take(&mut fields, "preview", "/preview")?
                        .as_bool()
                        .ok_or_else(|| invalid("/preview"))?
                };
                Operation::KnowledgeImport(crate::knowledge::ImportRequest {
                    operation,
                    fields: std::mem::take(&mut fields),
                    preview,
                })
            }
            "knowledge.metadata.inspect" => Operation::KnowledgeMetadata(
                crate::knowledge::MetadataRequest::Inspect(knowledge_source(&mut fields)?),
            ),
            "knowledge.metadata.edit" => {
                let source = knowledge_source(&mut fields)?;
                let expected_revision = integer(
                    &mut fields,
                    "expected_revision",
                    "/expected_revision",
                    0,
                    json::MAX_SAFE_INTEGER - 1,
                )?;
                let policy_digest = take(&mut fields, "policy_digest", "/policy_digest")?;
                let policy_digest = policy_digest
                    .as_str()
                    .filter(|s| is_digest(s))
                    .ok_or_else(|| invalid("/policy_digest"))?
                    .to_owned();
                let key = label(&mut fields, "idempotency_key", "/idempotency_key")?;
                let Value::Bool(preview) = take(&mut fields, "preview", "/preview")? else {
                    return Err(invalid("/preview"));
                };
                let title = take(&mut fields, "title", "/title")?;
                if !title.as_str().is_some_and(|s| {
                    !s.trim().is_empty() && s.len() <= 512 && !s.chars().any(char::is_control)
                }) {
                    return Err(invalid("/title"));
                }
                let tags = take(&mut fields, "tags", "/tags")?;
                let values = tags.as_arr().ok_or_else(|| invalid("/tags"))?;
                let mut unique = std::collections::BTreeSet::new();
                if values.len() > 32
                    || !values.iter().all(|v| {
                        v.as_str()
                            .is_some_and(|tag| valid_label(tag) && unique.insert(tag))
                    })
                {
                    return Err(invalid("/tags"));
                }
                let level = label(&mut fields, "authority_level", "/authority_level")?;
                let owner = label(&mut fields, "owner", "/owner")?;
                let metadata = json::obj([
                    ("title", title),
                    ("tags", tags),
                    ("authority_level", json::s(&level)),
                    ("owner", json::s(&owner)),
                ]);
                Operation::KnowledgeMetadata(crate::knowledge::MetadataRequest::Edit(
                    crate::knowledge::MetadataEdit {
                        source,
                        expected_revision,
                        policy_digest,
                        metadata,
                        key,
                        preview,
                    },
                ))
            }
            "knowledge.doctrine.edges" => {
                let job = take(&mut fields, "job", "/job")?;
                let job = job
                    .as_str()
                    .filter(|s| is_digest(s))
                    .ok_or_else(|| invalid("/job"))?;
                let node = take(&mut fields, "legacy_id", "/legacy_id")?;
                let node = node
                    .as_str()
                    .filter(|id| {
                        !id.is_empty()
                            && id.len() <= 128
                            && id
                                .bytes()
                                .all(|c| c.is_ascii_alphanumeric() || b"_.-".contains(&c))
                    })
                    .ok_or_else(|| invalid("/legacy_id"))?;
                let limit = integer(&mut fields, "limit", "/limit", 1, 50)? as usize;
                Operation::DoctrineEdges(job.into(), node.into(), limit)
            }
            "knowledge.provenance" => {
                let take_digest = |fields: &mut Map, name, pointer| {
                    take(fields, name, pointer)?
                        .as_str()
                        .filter(|s| is_digest(s))
                        .map(str::to_owned)
                        .ok_or_else(|| invalid(pointer))
                };
                let digest = take_digest(&mut fields, "digest", "/digest")?;
                let limit = integer(&mut fields, "limit", "/limit", 1, 50)? as usize;
                let (offset, selection) = if fields.contains_key("offset") {
                    (
                        integer(&mut fields, "offset", "/offset", 1, 524288)? as usize,
                        Some(take_digest(
                            &mut fields,
                            "selection_digest",
                            "/selection_digest",
                        )?),
                    )
                } else {
                    (0, None)
                };
                Operation::KnowledgeProvenance(crate::knowledge::ProvenancePage {
                    digest,
                    limit,
                    offset,
                    selection,
                })
            }
            "knowledge.browse" => Operation::KnowledgeBrowse(knowledge_page(&mut fields, false)?),
            "knowledge.search" | "knowledge.inspect" => {
                let Value::Str(query) = take(&mut fields, "query", "/query")? else {
                    return Err(invalid("/query"));
                };
                if query.len() > 256 {
                    return Err(invalid("/query"));
                }
                if operation == "knowledge.inspect" {
                    Operation::KnowledgeInspect(query, knowledge_page(&mut fields, true)?)
                } else {
                    Operation::KnowledgeSearch(query)
                }
            }
            "identity.grant-history" => {
                let after = if fields.contains_key("after") {
                    integer(&mut fields, "after", "/after", 0, json::MAX_SAFE_INTEGER)?
                } else {
                    0
                };
                let through = if fields.contains_key("through") {
                    Some(integer(
                        &mut fields,
                        "through",
                        "/through",
                        after,
                        json::MAX_SAFE_INTEGER,
                    )?)
                } else {
                    None
                };
                if after != 0 && through.is_none() {
                    return Err(invalid("/through"));
                }
                Operation::GrantHistory { after, through }
            }
            "identity.credential" => Operation::CredentialMetadata,
            "audit.export" => Operation::Audit(
                crate::audit::AuditOperation::Export,
                std::mem::take(&mut fields),
            ),
            "audit.verify" => Operation::Audit(
                crate::audit::AuditOperation::Verify,
                std::mem::take(&mut fields),
            ),
            "audit.search" => Operation::Audit(
                crate::audit::AuditOperation::Search,
                std::mem::take(&mut fields),
            ),
            "audit.timeline" => Operation::Audit(
                crate::audit::AuditOperation::Timeline,
                std::mem::take(&mut fields),
            ),
            "audit.transition_attempt" => Operation::Audit(
                crate::audit::AuditOperation::TransitionAttempt,
                std::mem::take(&mut fields),
            ),
            "audit.transition" => Operation::Audit(
                crate::audit::AuditOperation::Transition,
                std::mem::take(&mut fields),
            ),
            "audit.explain" => Operation::Audit(
                crate::audit::AuditOperation::Explain,
                std::mem::take(&mut fields),
            ),
            "packs.inspect" => pack_operation(PackOperation::Inspect, &mut fields)?,
            "packs.enable" => pack_operation(PackOperation::Enable, &mut fields)?,
            "packs.disable" => pack_operation(PackOperation::Disable, &mut fields)?,
            "packs.upgrade" => pack_operation(PackOperation::Upgrade, &mut fields)?,
            "packs.history" => pack_operation(PackOperation::History, &mut fields)?,
            "packs.preview" => pack_operation(PackOperation::Preview, &mut fields)?,
            "packs.recover" => pack_operation(PackOperation::Recover, &mut fields)?,
            _ => return Err(invalid("/operation")),
        };
        empty(&fields, "")?;
        match &operation {
            Operation::Evaluator(kind, fields) => check_lifecycle(fields, evaluator_fields(*kind))?,
            Operation::Waiver(kind, fields) => check_lifecycle(fields, waiver_fields(*kind))?,
            _ => {}
        }
        Ok(Self {
            scope,
            operation,
            binding,
        })
    }
}

enum LifecycleField {
    Label,
    Id,
    Name,
    Digest,
    Number(i64, i64),
    Presentation(usize),
    Reason,
    Entry,
    AnyJson,
}

impl LifecycleField {
    fn accepts(&self, value: &Value) -> bool {
        match self {
            Self::Label => value.as_str().is_some_and(valid_label),
            Self::Id => value.as_str().is_some_and(is_id),
            Self::Name => value.as_str().is_some_and(is_name),
            Self::Digest => value.as_str().is_some_and(is_digest),
            Self::Number(min, max) => value.as_int().is_some_and(|n| (*min..=*max).contains(&n)),
            Self::Presentation(max) => value
                .as_str()
                .is_some_and(|s| !s.is_empty() && s.len() <= *max),
            Self::Reason => value.as_str().is_some_and(|s| {
                !s.trim().is_empty() && s.chars().count() <= 500 && !s.chars().any(char::is_control)
            }),
            Self::Entry => writ_broker::contracts::RegistryEntry::validate(value).is_ok(),
            Self::AnyJson => true,
        }
    }
}

type LifecycleFields = &'static [(&'static str, &'static str, LifecycleField)];

fn check_lifecycle(
    fields: &Map,
    contract: &[(&str, &'static str, LifecycleField)],
) -> DecodeResult<()> {
    for (name, pointer, domain) in contract {
        match fields.get(*name) {
            Some(value) if domain.accepts(value) => {}
            _ => return Err(invalid(pointer)),
        }
    }
    if fields.len() != contract.len() {
        return Err(invalid(""));
    }
    Ok(())
}

fn pack_operation(operation: PackOperation, fields: &mut Map) -> DecodeResult<Operation> {
    use LifecycleField::{AnyJson, Digest, Label, Number, Presentation};
    use PackOperation::*;
    let mut required = Vec::new();
    if operation != Recover {
        required.push(("pack_id", "/pack_id", Presentation(64)));
        if operation != History {
            required.push(("pack_version", "/pack_version", Presentation(32)));
        }
    }
    if matches!(operation, Run | Result) {
        required.push(("run_id", "/run_id", Label));
        if operation == Run {
            required.push(("workflow_id", "/workflow_id", Label));
            required.push(("query", "/query", Presentation(256)));
        }
        check_lifecycle(fields, &required)?;
        return Ok(Operation::Pack(operation, std::mem::take(fields)));
    }
    let change = if operation == Preview {
        required.push(("operation", "/pack_operation", Presentation(8)));
        let change = fields
            .get("pack_operation")
            .and_then(Value::as_str)
            .and_then(|name| PackOperation::change(name).ok())
            .ok_or_else(|| invalid("/pack_operation"))?;
        let value = fields
            .remove("pack_operation")
            .ok_or_else(|| invalid("/pack_operation"))?;
        fields.insert("operation".into(), value);
        change
    } else {
        operation
    };
    if !change.read_only() {
        required.push(("expected_revision", "/expected_revision", Number(0, 512)));
        if change == Install {
            required.push(("envelope", "/envelope", AnyJson));
        }
    }
    if !operation.read_only() || operation == Recover {
        required.push(("idempotency_key", "/idempotency_key", Label));
    }
    if !operation.read_only() {
        required.push(("intent_digest", "/intent_digest", Digest));
        required.push(("presentation", "/presentation", Presentation(512)));
        if operation.destructive() {
            required.push(("confirmation", "/confirmation", Presentation(192)));
        }
    }
    check_lifecycle(fields, &required)?;
    Ok(Operation::Pack(operation, std::mem::take(fields)))
}

fn contract_operation(operation: ContractOperation, fields: &mut Map) -> DecodeResult<Operation> {
    use ContractOperation::*;
    use LifecycleField::*;

    const ID: (&str, &str, LifecycleField) = ("contract_id", "/contract_id", Presentation(192));
    const VERSION: (&str, &str, LifecycleField) =
        ("contract_version", "/contract_version", Presentation(32));
    const REPLACEMENT: (&str, &str, LifecycleField) = (
        "replacement_version",
        "/replacement_version",
        Presentation(32),
    );
    const END: (&str, &str, LifecycleField) = ("end_date", "/end_date", Presentation(10));
    const REVISION: (&str, &str, LifecycleField) = (
        "expected_revision",
        "/expected_revision",
        Number(0, json::MAX_SAFE_INTEGER - 1),
    );
    const KEY: (&str, &str, LifecycleField) = ("idempotency_key", "/idempotency_key", Label);
    const DIGEST: (&str, &str, LifecycleField) = ("intent_digest", "/intent_digest", Digest);
    const PROOF: (&str, &str, LifecycleField) =
        ("presentation", "/presentation", Presentation(512));
    const CONFIRM: (&str, &str, LifecycleField) =
        ("confirmation", "/confirmation", Presentation(256));
    const SCHEMA: (&str, &str, LifecycleField) = ("schema", "/schema", AnyJson);
    const EXAMPLE: (&str, &str, LifecycleField) = ("example", "/example", AnyJson);
    const CHANGE: (&str, &str, LifecycleField) = ("change", "/change", Label);
    const ACK: &str = "acknowledge_self_publication";

    let change = fields.get("change").and_then(Value::as_str);
    let required: LifecycleFields = match operation {
        Browse => &[],
        Inspect => &[ID],
        ValidateSchema => &[SCHEMA],
        ValidateExample => &[ID, VERSION, EXAMPLE],
        Create => &[ID, VERSION, SCHEMA, REVISION, KEY],
        Preview => match change {
            Some("publish" | "retire") => &[CHANGE, ID, VERSION, REVISION],
            Some("deprecate") => &[CHANGE, ID, VERSION, REVISION, REPLACEMENT, END],
            _ => return Err(invalid("/change")),
        },
        Publish => &[ID, VERSION, REVISION, KEY, DIGEST, PROOF],
        Deprecate => &[
            ID,
            VERSION,
            REVISION,
            REPLACEMENT,
            END,
            KEY,
            DIGEST,
            PROOF,
            CONFIRM,
        ],
        Retire => &[ID, VERSION, REVISION, KEY, DIGEST, PROOF, CONFIRM],
        Recover => &[KEY],
    };
    let ack = if operation == Publish || (operation == Preview && change == Some("publish")) {
        fields.remove(ACK)
    } else {
        None
    };
    if ack.as_ref().is_some_and(|value| value.as_bool().is_none()) {
        return Err(invalid("/acknowledge_self_publication"));
    }
    let preview = if operation == Create {
        fields.remove("preview")
    } else {
        None
    };
    if preview.as_ref().is_some_and(|v| v.as_bool().is_none()) {
        return Err(invalid("/preview"));
    }
    check_lifecycle(fields, required)?;
    if let Some(preview) = preview {
        fields.insert("preview".into(), preview);
    }
    if let Some(ack) = ack {
        fields.insert(ACK.into(), ack);
    }
    let mut fields = std::mem::take(fields);
    if let Some(version) = fields.remove("contract_version") {
        fields.insert("version".into(), version);
    }
    Ok(Operation::Contract(operation, fields))
}

fn evaluator_fields(operation: EvaluatorOperation) -> LifecycleFields {
    use EvaluatorOperation::*;
    use LifecycleField::*;

    const REVISION: (&str, &str, LifecycleField) = (
        "expected_revision",
        "/expected_revision",
        Number(0, json::MAX_SAFE_INTEGER - 1),
    );
    const ENTRY: (&str, &str, LifecycleField) = ("entry", "/entry", Entry);
    const ID: (&str, &str, LifecycleField) = ("evaluator_id", "/evaluator_id", Name);
    const KEY: (&str, &str, LifecycleField) = ("idempotency_key", "/idempotency_key", Label);
    const DIGEST: (&str, &str, LifecycleField) = ("intent_digest", "/intent_digest", Digest);
    const PROOF: (&str, &str, LifecycleField) =
        ("presentation", "/presentation", Presentation(512));
    match operation {
        Inspect => &[
            ID,
            ("after", "/after", Number(0, json::MAX_SAFE_INTEGER)),
            ("limit", "/limit", Number(1, MAX_HISTORY)),
        ],
        PreviewPublish => &[REVISION, ENTRY],
        PreviewRevoke => &[REVISION, ID],
        Publish => &[REVISION, ENTRY, KEY, DIGEST, PROOF],
        Revoke => &[REVISION, ID, KEY, DIGEST, PROOF],
        Recover => &[KEY],
    }
}

fn waiver_fields(operation: WaiverOperation) -> LifecycleFields {
    use LifecycleField::*;
    use WaiverOperation::*;

    const TRANSITION: (&str, &str, LifecycleField) = ("transition_ref", "/transition_ref", Id);
    const WAIVER: (&str, &str, LifecycleField) = ("waiver_id", "/waiver_id", Digest);
    const KEY: (&str, &str, LifecycleField) = ("idempotency_key", "/idempotency_key", Label);
    const DISPATCH: (&str, &str, LifecycleField) = ("dispatch_key", "/dispatch_key", Label);
    match operation {
        Request => &[
            TRANSITION,
            ("workflow_id", "/workflow_id", Name),
            ("from_state", "/from_state", Name),
            ("to_state", "/to_state", Name),
            (
                "expected_revision",
                "/expected_revision",
                Number(0, json::MAX_SAFE_INTEGER),
            ),
            ("criterion_id", "/criterion_id", Name),
            ("reason", "/reason", Reason),
        ],
        Begin => &[
            TRANSITION,
            WAIVER,
            KEY,
            ("approver_issuer", "/approver_issuer", Label),
            ("approver_subject", "/approver_subject", Label),
        ],
        Finish => &[
            TRANSITION,
            WAIVER,
            KEY,
            DISPATCH,
            ("challenge_id", "/challenge_id", Id),
            ("presentation", "/presentation", Presentation(16 * 1024)),
        ],
        Inspect => &[WAIVER],
        Validate => &[TRANSITION, WAIVER],
        Recover => &[DISPATCH],
    }
}

fn decode_mutation(fields: &mut Map, operation: &str) -> DecodeResult<Operation> {
    let id = label(fields, "id", "/id")?;
    let revisions = if operation == "edit" {
        (1, json::MAX_SAFE_INTEGER)
    } else {
        (0, 0)
    };
    let expected_revision = integer(
        fields,
        "expected_revision",
        "/expected_revision",
        revisions.0,
        revisions.1,
    )?;
    let key = label(fields, "idempotency_key", "/idempotency_key")?;
    let Value::Bool(preview) = take(fields, "preview", "/preview")? else {
        return Err(invalid("/preview"));
    };
    let change = if operation == "clone" {
        Change::Clone(reference(fields, "source", "/source")?)
    } else {
        let candidate = take(fields, "candidate", "/candidate")?;
        if !matches!(candidate, Value::Obj(_)) {
            return Err(invalid("/candidate"));
        }
        if json::canonical(&candidate)
            .map_err(|_| invalid("/candidate"))?
            .len()
            > MAX_CANDIDATE
        {
            return Err(Diagnostic {
                code: Error::LimitExceeded,
                pointer: "/candidate",
            });
        }
        if operation == "edit" {
            Change::Edit(candidate)
        } else {
            Change::Create(candidate)
        }
    };
    Ok(Operation::Mutation(Mutation {
        id,
        expected_revision,
        key,
        preview,
        change,
    }))
}

fn decode_publication(fields: &mut Map, operation: &str) -> DecodeResult<PublicationRequest> {
    if operation == "policy.lifecycle.inspect" {
        return Ok(PublicationRequest::Lifecycle {
            after: integer(fields, "after", "/after", 0, json::MAX_SAFE_INTEGER)?,
            limit: integer(fields, "limit", "/limit", 1, MAX_HISTORY)? as usize,
        });
    }
    if operation == "publication_history" {
        return Ok(PublicationRequest::History {
            after: integer(fields, "after", "/after", 0, json::MAX_SAFE_INTEGER)?,
            limit: integer(fields, "limit", "/limit", 1, MAX_HISTORY)? as usize,
        });
    }
    let expected_revision = integer(
        fields,
        "expected_revision",
        "/expected_revision",
        0,
        json::MAX_SAFE_INTEGER,
    )?;
    let publication_version = integer(
        fields,
        "publication_version",
        "/publication_version",
        1,
        MAX_PUBLICATION_VERSION,
    )?;
    if matches!(operation, "preview_deactivate" | "deactivate") {
        if fields.contains_key("publication") {
            let draft = reference(fields, "draft", "/draft")?;
            let publication = take(fields, "publication", "/publication")?;
            let candidate =
                Publication::from_value(&publication).map_err(|_| invalid("/publication"))?;
            let Value::Bool(acknowledge_self) =
                take(fields, "acknowledge_self", "/acknowledge_self")?
            else {
                return Err(invalid("/acknowledge_self"));
            };
            return Ok(PublicationRequest::OptionalRemoval {
                draft,
                expected_revision,
                publication_version,
                candidate: Box::new(candidate),
                policy_id: label(fields, "policy_id", "/policy_id")?,
                confirmation: confirmation(fields)?,
                acknowledge_self,
                key: label(fields, "idempotency_key", "/idempotency_key")?,
                approval: if operation == "deactivate" {
                    Some(presentation(fields)?)
                } else {
                    None
                },
            });
        }
        return Ok(PublicationRequest::Deactivate {
            expected_revision,
            publication_version,
            policy_id: label(fields, "policy_id", "/policy_id")?,
            confirmation: confirmation(fields)?,
        });
    }
    let Value::Bool(acknowledge_self) = take(fields, "acknowledge_self", "/acknowledge_self")?
    else {
        return Err(invalid("/acknowledge_self"));
    };
    let key = label(fields, "idempotency_key", "/idempotency_key")?;
    if matches!(operation, "preview_publish" | "publish") {
        let draft = reference(fields, "draft", "/draft")?;
        let publication = take(fields, "publication", "/publication")?;
        let candidate =
            Publication::from_value(&publication).map_err(|_| invalid("/publication"))?;
        if operation == "preview_publish" {
            return Ok(PublicationRequest::PreviewPublish {
                draft,
                expected_revision,
                publication_version,
                candidate,
                acknowledge_self,
                key,
            });
        }
        let (intent_digest, presentation) = presentation(fields)?;
        return Ok(PublicationRequest::Publish {
            draft,
            expected_revision,
            publication_version,
            candidate,
            acknowledge_self,
            intent_digest,
            key,
            presentation,
        });
    }
    if matches!(operation, "preview_retire" | "retire") {
        let confirmation = confirmation(fields)?;
        if operation == "preview_retire" {
            return Ok(PublicationRequest::PreviewRetire {
                expected_revision,
                publication_version,
                acknowledge_self,
                key,
                confirmation,
            });
        }
        let (intent_digest, presentation) = presentation(fields)?;
        return Ok(PublicationRequest::Retire {
            expected_revision,
            publication_version,
            acknowledge_self,
            key,
            confirmation,
            intent_digest,
            presentation,
        });
    }
    if operation == "preview_rollback" {
        return Ok(PublicationRequest::PreviewRollback {
            expected_revision,
            publication_version,
            acknowledge_self,
            key,
        });
    }
    let (intent_digest, presentation) = presentation(fields)?;
    Ok(PublicationRequest::Rollback {
        expected_revision,
        publication_version,
        acknowledge_self,
        intent_digest,
        key,
        presentation,
    })
}

fn confirmation(fields: &mut Map) -> DecodeResult<String> {
    match take(fields, "confirmation", "/confirmation")? {
        Value::Str(value)
            if !value.is_empty() && value.len() <= 75 && !value.chars().any(char::is_control) =>
        {
            Ok(value)
        }
        _ => Err(invalid("/confirmation")),
    }
}

fn presentation(fields: &mut Map) -> DecodeResult<(String, Vec<u8>)> {
    let Value::Str(digest) = take(fields, "intent_digest", "/intent_digest")? else {
        return Err(invalid("/intent_digest"));
    };
    if !is_digest(&digest) {
        return Err(invalid("/intent_digest"));
    }
    let Value::Str(presentation) = take(fields, "presentation", "/presentation")? else {
        return Err(invalid("/presentation"));
    };
    if presentation.is_empty() || presentation.len() > MAX_PRESENTATION {
        return Err(invalid("/presentation"));
    }
    Ok((digest, presentation.into_bytes()))
}

fn object(value: Value, pointer: &'static str) -> DecodeResult<Map> {
    match value {
        Value::Obj(fields) => Ok(fields),
        _ => Err(invalid(pointer)),
    }
}

fn knowledge_page(fields: &mut Map, default_limit: bool) -> DecodeResult<crate::knowledge::Browse> {
    let limit = if default_limit && !fields.contains_key("limit") {
        50
    } else {
        integer(fields, "limit", "/limit", 1, 50)? as usize
    };
    let cursor = if fields.contains_key("after") {
        let digest = |fields: &mut Map, name, pointer| {
            let value = take(fields, name, pointer)?;
            value
                .as_str()
                .filter(|v| is_digest(v))
                .map(str::to_owned)
                .ok_or_else(|| invalid(pointer))
        };
        Some(crate::knowledge::BrowseCursor {
            after: digest(fields, "after", "/after")?,
            selection: digest(fields, "selection_digest", "/selection_digest")?,
        })
    } else {
        None
    };
    Ok(crate::knowledge::Browse { limit, cursor })
}

fn knowledge_source(fields: &mut Map) -> DecodeResult<String> {
    let value = take(fields, "source", "/source")?;
    value
        .as_str()
        .filter(|s| !s.trim().is_empty() && s.len() <= 4096)
        .map(str::to_owned)
        .ok_or_else(|| invalid("/source"))
}

fn take(fields: &mut Map, field: &str, pointer: &'static str) -> DecodeResult<Value> {
    fields.remove(field).ok_or_else(|| invalid(pointer))
}

fn empty(fields: &Map, pointer: &'static str) -> DecodeResult<()> {
    if fields.is_empty() {
        Ok(())
    } else {
        Err(invalid(pointer))
    }
}

fn memory_identifier(fields: &mut Map, field: &str, pointer: &'static str) -> DecodeResult<String> {
    match take(fields, field, pointer)? {
        Value::Str(id)
            if id.len() <= 96
                && id.as_bytes().first().is_some_and(u8::is_ascii_lowercase)
                && id.bytes().all(|b| {
                    b.is_ascii_lowercase() || b.is_ascii_digit() || matches!(b, b'.' | b'_' | b'-')
                }) =>
        {
            Ok(id)
        }
        _ => Err(invalid(pointer)),
    }
}

fn label(fields: &mut Map, field: &str, pointer: &'static str) -> DecodeResult<String> {
    match take(fields, field, pointer)? {
        Value::Str(value) if valid_label(&value) => Ok(value),
        _ => Err(invalid(pointer)),
    }
}

fn integer(
    fields: &mut Map,
    field: &str,
    pointer: &'static str,
    min: i64,
    max: i64,
) -> DecodeResult<i64> {
    match take(fields, field, pointer)? {
        Value::Int(value) if (min..=max).contains(&value) => Ok(value),
        _ => Err(invalid(pointer)),
    }
}

fn reference(fields: &mut Map, field: &str, pointer: &'static str) -> DecodeResult<DraftRef> {
    let mut fields = object(take(fields, field, pointer)?, pointer)?;
    let draft = DraftRef {
        id: label(&mut fields, "id", pointer)?,
        revision: integer(&mut fields, "revision", pointer, 1, json::MAX_SAFE_INTEGER)?,
    };
    empty(&fields, pointer)?;
    Ok(draft)
}

fn corpus(fields: &mut Map) -> DecodeResult<Value> {
    match take(fields, "corpus", "/corpus")? {
        Value::Arr(rows) if rows.len() <= MAX_CORPUS => Ok(Value::Arr(rows)),
        Value::Arr(_) => Err(Diagnostic {
            code: Error::LimitExceeded,
            pointer: "/corpus",
        }),
        _ => Err(invalid("/corpus")),
    }
}

/// Authenticate, decode and check resource access before a fixture host opens any owner.
pub fn preflight_v1(
    authority: &dyn Authenticator,
    credential: &[u8],
    request: &[u8],
    allow_self_publication: bool,
    policy_inspection_only: bool,
) -> std::result::Result<RequestV1, Vec<u8>> {
    let principal = crate::authenticate(Some(authority), credential).map_err(error_response)?;
    let request = RequestV1::decode(request).map_err(encode_error)?;
    let installation = match &request.operation {
        Operation::InstallationLogging(settings) => Some(&settings.installation),
        Operation::SecurityPosture(installation, ..) => Some(installation),
        _ => None,
    };
    if let Some(installation) = installation {
        let guard = authority
            .pin(credential)
            .ok_or_else(|| error_response(Error::Unauthorized))?;
        if !guard.installation_admin(&request.scope, installation) {
            return Err(error_response(Error::NotFound));
        }
    }
    if policy_inspection_only && !request.reads_policy_lifecycle() {
        return Err(error_response(Error::InvalidRequest));
    }
    crate::authorize_resource(
        &principal,
        &request.scope,
        &request.operation,
        allow_self_publication,
    )
    .map_err(error_response)?;
    Ok(request)
}

/// Shared byte boundary for the headless fixture and embedding API.
pub fn execute_v1(
    store: &Store,
    authority: Option<&dyn Authenticator>,
    credential: &[u8],
    request: &[u8],
) -> Vec<u8> {
    execute_v1_with_service(&Service::new(store, authority), credential, request)
}

/// Compatibility entry point for the existing publication client.
pub fn execute_v1_with_publication(
    service: &Service<'_>,
    credential: &[u8],
    request: &[u8],
) -> Vec<u8> {
    execute_v1_with_service(service, credential, request)
}

/// Shared byte boundary for the configured management application service.
pub fn execute_v1_with_service(
    service: &Service<'_>,
    credential: &[u8],
    request: &[u8],
) -> Vec<u8> {
    let principal = match service.authenticate(credential) {
        Ok(principal) => principal,
        Err(error) => return error_response(error),
    };
    let request = match RequestV1::decode(request) {
        Ok(request) => request,
        Err(diagnostic) => return encode_error(diagnostic),
    };
    match service.dispatch(credential, principal, request) {
        Ok(response) => response.encode(),
        Err(error) => error_response(error),
    }
}

impl ResponseV1 {
    pub fn encode(self) -> Vec<u8> {
        let result = match self {
            Self::Mutation(receipt) => json::obj([
                ("revision", Value::Int(receipt.revision)),
                ("audit_id", nullable_int(receipt.audit_id)),
            ]),
            Self::Version(version) => version_value(version),
            Self::History { versions, next } => json::obj([
                (
                    "versions",
                    Value::Arr(versions.into_iter().map(version_value).collect()),
                ),
                ("next", nullable_int(next)),
            ]),
            Self::Validation(value)
            | Self::Simulation(value)
            | Self::Comparison(value)
            | Self::Publication(value)
            | Self::Contract(value)
            | Self::Metadata(value)
            | Self::Audit(value)
            | Self::Pack(value)
            | Self::Evaluator(value)
            | Self::Waiver(value) => value,
        };
        encode(json::obj([
            ("version", json::s(API_VERSION)),
            ("ok", Value::Bool(true)),
            ("result", result),
        ]))
    }
}

fn version_value(version: Version) -> Value {
    json::obj([
        ("id", json::s(&version.draft.id)),
        ("revision", Value::Int(version.draft.revision)),
        ("digest", json::s(&version.digest)),
        (
            "source",
            version.source.map_or(Value::Null, |draft| {
                json::obj([
                    ("id", json::s(&draft.id)),
                    ("revision", Value::Int(draft.revision)),
                ])
            }),
        ),
    ])
}

fn nullable_int(value: Option<i64>) -> Value {
    value.map_or(Value::Null, Value::Int)
}

pub fn error_response(error: Error) -> Vec<u8> {
    encode_error(Diagnostic {
        code: error,
        pointer: "",
    })
}

fn encode_error(diagnostic: Diagnostic) -> Vec<u8> {
    let help = diagnostic.code.help();
    json::obj([
        ("version", json::s(API_VERSION)),
        ("ok", Value::Bool(false)),
        (
            "error",
            json::obj([
                ("code", json::s(help.code)),
                ("message", json::s(&help.description())),
                ("pointer", json::s(diagnostic.pointer)),
            ]),
        ),
    ])
    .to_json_text()
    .into_bytes()
}

fn encode(value: Value) -> Vec<u8> {
    json::canonical(&value).map_or_else(|_| error_response(Error::Unavailable), String::into_bytes)
}
