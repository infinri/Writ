//! Disposable policy management at the typed /manage/v1 boundary.

pub mod audit;
pub mod audit_export;
mod boundary;
pub mod comparison;
#[cfg(feature = "fixtures")]
pub mod contract_fixture;
pub mod contract_registry;
mod contract_validation;
pub mod contracts;
mod evaluation;
#[cfg(feature = "fixtures")]
pub mod evaluator_fixture;
pub mod identity;
pub mod knowledge;
mod lifecycle;
pub mod managed_evaluator;
pub mod managed_waiver;
pub mod memory;
#[cfg(feature = "fixtures")]
pub mod pack_fixture;
pub mod pack_registry;
pub mod packs;
mod publication;
mod search;
mod store;
#[cfg(feature = "fixtures")]
pub mod waiver_fixture;
mod wire;

#[cfg(feature = "fixtures")]
pub mod fixture;

pub mod error_help;
pub mod settings;

pub use boundary::PublicationBoundary;
pub use contracts::{ContractBoundary, ContractOperation};
pub use lifecycle::{
    EvaluatorBoundary, EvaluatorOperation, LifecycleCall, LifecycleKind, WaiverBoundary,
    WaiverOperation,
};
pub use packs::{PackBoundary, PackOperation};
pub use publication::PublicationRequest;
pub use store::Store;
pub use wire::{
    error_response, execute_v1, execute_v1_with_publication, execute_v1_with_service, preflight_v1,
    RequestV1, ResponseV1,
};

use writ_kernel::json::{self, Digest, Value};

pub const MAX_CREDENTIAL: usize = 512;
pub const MAX_REQUEST: usize = 40 * 1024;
pub const MAX_CANDIDATE: usize = 32 * 1024;

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Scope {
    pub tenant: String,
    pub project: String,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Realm {
    Management,
    ManagementService,
    Agent,
    Adapter,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Role {
    Viewer,
    PolicyAuthor,
    Publisher,
    WaiverOperator,
    SecurityAuditor,
    MemorySteward,
    KnowledgeCurator,
    IntegrationAdmin,
    Operator,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Grant {
    pub scope: Scope,
    pub role: Role,
}

/// Only the configured authenticator can supply this data to the application service.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Principal {
    pub realm: Realm,
    pub subject: String,
    pub grants: Vec<Grant>,
}

/// Trusted host-side boundary for current identity and grants. No wire fields supply either.
pub trait Authenticator {
    fn pin_requests(&self) -> bool {
        false
    }

    fn credential_metadata(&self, _credential: &[u8]) -> Option<Value> {
        None
    }

    fn authenticate(&self, credential: &[u8]) -> Option<Principal>;

    /// Pin current credential, identity and grant state until the returned guard is dropped.
    /// Lifecycle writes require this capability. Authority changes must order against a live
    /// guard. A guard must not re-enter the management service or the owning stores.
    fn pin(&self, _credential: &[u8]) -> Option<Box<dyn PinnedPrincipal + '_>> {
        None
    }
}

pub trait PinnedPrincipal {
    fn principal(&self) -> &Principal;

    fn installation_admin(&self, _scope: &Scope, _installation: &str) -> bool {
        false
    }

    /// Read an immutable page of scoped role changes from this credential snapshot.
    fn grant_history(&self, _scope: &Scope, _after: i64, _through: Option<i64>) -> Result<Value> {
        Err(Error::Unavailable)
    }

    fn search_subjects(&self, _scope: &Scope, _term: &str, _limit: i64) -> Result<Vec<Value>> {
        Err(Error::Unavailable)
    }

    /// Session identifier and authorization revision from the pinned credential catalog.
    fn session_binding(&self) -> Option<(String, i64)> {
        None
    }

    /// Recheck time-dependent credential validity without releasing the pinned state.
    fn still_valid(&self) -> bool {
        true
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct DraftRef {
    pub id: String,
    pub revision: i64,
}

pub(crate) struct Draft {
    pub id: String,
    pub revision: i64,
    pub candidate: Value,
    pub source: Option<DraftRef>,
}

pub(crate) struct Mutation {
    pub id: String,
    pub expected_revision: i64,
    pub key: String,
    pub preview: bool,
    pub change: Change,
}

pub(crate) enum Change {
    Create(Value),
    Edit(Value),
    Clone(DraftRef),
}

#[derive(Debug, PartialEq, Eq)]
pub struct Receipt {
    pub revision: i64,
    pub audit_id: Option<i64>,
}

pub(crate) struct History {
    pub versions: Vec<Version>,
    pub next: Option<i64>,
}

#[derive(Debug, PartialEq, Eq)]
pub struct Version {
    pub draft: DraftRef,
    pub digest: String,
    pub source: Option<DraftRef>,
}

impl TryFrom<Draft> for Version {
    type Error = Error;

    fn try_from(draft: Draft) -> Result<Self> {
        let candidate = json::canonical(&draft.candidate).map_err(|_| Error::Unavailable)?;
        Ok(Self {
            draft: DraftRef {
                id: draft.id,
                revision: draft.revision,
            },
            digest: Digest::of_bytes(candidate.as_bytes()).to_string(),
            source: draft.source,
        })
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Error {
    InvalidRequest,
    Unauthorized,
    NotFound,
    RevisionConflict,
    IdempotencyConflict,
    LimitExceeded,
    Unavailable,
    InvalidPolicy,
    ProtectedContract,
    InvalidContract,
    InvalidPack,
    PackConflict,
    IncompatibleContract,
    ActiveDependents,
    Unsupported,
}

pub type Result<T> = std::result::Result<T, Error>;

fn valid_label(label: &str) -> bool {
    !label.is_empty()
        && label.len() <= 64
        && label
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'_' | b'-'))
}

pub trait OperationsBoundary {
    fn posture(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        installation: &str,
        offset: i64,
        snapshot: Option<&str>,
    ) -> Result<Value>;
    fn integrations(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        term: &str,
        limit: usize,
    ) -> Result<Vec<Value>>;
    fn coverage(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        adapter: &str,
        after: i64,
        snapshot: Option<&str>,
    ) -> Result<Value>;
    fn health(&self, scope: &Scope, guard: &dyn PinnedPrincipal) -> Result<Value>;
    fn metrics(&self, scope: &Scope, guard: &dyn PinnedPrincipal, window: i64) -> Result<Value>;
    fn warnings(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        class: Option<&str>,
        after: Option<&str>,
        snapshot: Option<&str>,
    ) -> Result<Value>;
}

/// The independently admitted installation's local approval listener. The management plane only locates it.
pub trait ApprovalChannelBoundary {
    fn landing(&self, scope: &Scope, guard: &dyn PinnedPrincipal) -> Result<Value>;
}

pub struct Service<'a> {
    approval_channel: Option<&'a dyn ApprovalChannelBoundary>,
    operations: Option<&'a dyn OperationsBoundary>,
    store: &'a Store,
    authority: Option<&'a dyn Authenticator>,
    publication: Option<&'a dyn PublicationBoundary>,
    records: Option<&'a comparison::RecordedTransitions>,
    audit: Option<&'a audit::AuditReader>,
    logging: Option<&'a dyn settings::LoggingBoundary>,
    knowledge: Option<&'a dyn knowledge::KnowledgeBoundary>,
    source_metadata: Option<&'a dyn knowledge::MetadataBoundary>,
    imports: Option<&'a dyn knowledge::ImportBoundary>,
    knowledge_health: Option<&'a dyn knowledge::HealthBoundary>,
    knowledge_lifecycle: Option<&'a dyn knowledge::LifecycleBoundary>,
    memory: Option<&'a memory::MemoryReader>,
    memory_lifecycle: Option<&'a dyn memory::MemoryLifecycle>,
    memory_graph: Option<&'a dyn memory::MemoryGraph>,
    evaluator: Option<&'a dyn EvaluatorBoundary>,
    contracts: Option<&'a dyn ContractBoundary>,
    packs: Option<&'a dyn PackBoundary>,
    waiver: Option<&'a dyn WaiverBoundary>,
    allow_self_publication: bool,
}

impl<'a> Service<'a> {
    pub fn new(store: &'a Store, authority: Option<&'a dyn Authenticator>) -> Self {
        Self {
            store,
            authority,
            operations: None,
            approval_channel: None,
            publication: None,
            records: None,
            audit: None,
            logging: None,
            knowledge: None,
            source_metadata: None,
            imports: None,
            knowledge_health: None,
            knowledge_lifecycle: None,
            memory: None,
            memory_lifecycle: None,
            memory_graph: None,
            evaluator: None,
            contracts: None,
            packs: None,
            waiver: None,
            allow_self_publication: false,
        }
    }

    /// Connect to the separately configured publication registry.
    pub fn with_publication(mut self, boundary: &'a dyn PublicationBoundary) -> Self {
        self.publication = Some(boundary);
        self
    }

    pub fn with_recorded_transitions(
        mut self,
        records: &'a comparison::RecordedTransitions,
    ) -> Self {
        self.records = Some(records);
        self
    }

    pub fn with_knowledge_lifecycle(mut self, owner: &'a dyn knowledge::LifecycleBoundary) -> Self {
        self.knowledge_lifecycle = Some(owner);
        self
    }

    pub fn with_installation_logging(mut self, owner: &'a dyn settings::LoggingBoundary) -> Self {
        self.logging = Some(owner);
        self
    }

    pub fn with_knowledge_health(mut self, owner: &'a dyn knowledge::HealthBoundary) -> Self {
        self.knowledge_health = Some(owner);
        self
    }

    pub fn with_imports(mut self, imports: &'a dyn knowledge::ImportBoundary) -> Self {
        self.imports = Some(imports);
        self
    }

    pub fn with_source_metadata(mut self, owner: &'a dyn knowledge::MetadataBoundary) -> Self {
        self.source_metadata = Some(owner);
        self
    }

    pub fn with_knowledge(mut self, knowledge: &'a dyn knowledge::KnowledgeBoundary) -> Self {
        self.knowledge = Some(knowledge);
        self
    }

    pub fn with_approval_channel(mut self, owner: &'a dyn ApprovalChannelBoundary) -> Self {
        self.approval_channel = Some(owner);
        self
    }

    pub fn with_operations(mut self, owner: &'a dyn OperationsBoundary) -> Self {
        self.operations = Some(owner);
        self
    }

    pub fn with_memory_graph(mut self, graph: &'a dyn memory::MemoryGraph) -> Self {
        self.memory_graph = Some(graph);
        self
    }

    pub fn with_memory_lifecycle(mut self, owner: &'a dyn memory::MemoryLifecycle) -> Self {
        self.memory_lifecycle = Some(owner);
        self
    }

    pub fn with_memory(mut self, memory: &'a memory::MemoryReader) -> Self {
        self.memory = Some(memory);
        self
    }

    pub fn with_audit(mut self, reader: &'a audit::AuditReader) -> Self {
        self.audit = Some(reader);
        self
    }

    pub fn with_evaluator(mut self, boundary: &'a dyn EvaluatorBoundary) -> Self {
        self.evaluator = Some(boundary);
        self
    }

    pub fn with_packs(mut self, boundary: &'a dyn PackBoundary) -> Self {
        self.packs = Some(boundary);
        self
    }

    pub fn with_contracts(mut self, boundary: &'a dyn ContractBoundary) -> Self {
        self.contracts = Some(boundary);
        self
    }

    pub fn with_waiver(mut self, boundary: &'a dyn WaiverBoundary) -> Self {
        self.waiver = Some(boundary);
        self
    }

    /// Enable explicit, audited author and publisher overlap for the local fixture.
    pub fn allow_self_publication(mut self) -> Self {
        self.allow_self_publication = true;
        self
    }

    fn authenticate(&self, credential: &[u8]) -> Result<Principal> {
        authenticate(self.authority, credential)
    }

    pub fn execute(&self, credential: &[u8], request: RequestV1) -> Result<ResponseV1> {
        self.dispatch(credential, self.authenticate(credential)?, request)
    }

    /// Render an authorized advisory read while its authenticated identity and
    /// scope grants are still pinned. The presentation receives only the
    /// decoded view and the owner response. Mutations have no presentation.
    pub fn present_advisory<T>(
        &self,
        credential: &[u8],
        request: RequestV1,
        present: impl FnOnce(&Scope, &'static str, ResponseV1) -> Result<T>,
    ) -> Result<T> {
        let (scope, operation) = request.advisory_view().ok_or(Error::InvalidRequest)?;
        let scope = scope.clone();
        self.dispatch_with(
            credential,
            self.authenticate(credential)?,
            request,
            |response| present(&scope, operation, response),
        )
    }

    fn dispatch(
        &self,
        credential: &[u8],
        principal: Principal,
        request: RequestV1,
    ) -> Result<ResponseV1> {
        self.dispatch_with(credential, principal, request, Ok)
    }

    fn dispatch_with<T>(
        &self,
        credential: &[u8],
        principal: Principal,
        request: RequestV1,
        present: impl FnOnce(ResponseV1) -> Result<T>,
    ) -> Result<T> {
        let identity_guard = if self.authority.is_some_and(|owner| owner.pin_requests()) {
            let guard = self
                .authority
                .and_then(|owner| owner.pin(credential))
                .ok_or(Error::Unauthorized)?;
            if !guard.still_valid() || guard.principal() != &principal {
                return Err(Error::Unauthorized);
            }
            Some(guard)
        } else {
            None
        };
        let read_only = request.is_observation();
        let response =
            self.dispatch_pinned(credential, principal, request, identity_guard.as_deref())?;
        let response = present(response)?;
        if read_only && identity_guard.is_some_and(|guard| !guard.still_valid()) {
            return Err(Error::Unauthorized);
        }
        Ok(response)
    }

    fn dispatch_pinned(
        &self,
        credential: &[u8],
        principal: Principal,
        request: RequestV1,
        _identity_guard: Option<&dyn PinnedPrincipal>,
    ) -> Result<ResponseV1> {
        use wire::Operation;
        let RequestV1 {
            scope,
            operation,
            binding,
        } = request;
        authorize_resource(&principal, &scope, &operation, self.allow_self_publication)?;
        if let Operation::Publication(request) = operation {
            let check = publication_reader_or_publisher(&request);
            let pinned = if matches!(
                &request,
                PublicationRequest::Retire { .. }
                    | PublicationRequest::OptionalRemoval {
                        approval: Some(_),
                        ..
                    }
            ) {
                Some(
                    self.authority
                        .and_then(|authority| authority.pin(credential))
                        .ok_or(Error::Unauthorized)?,
                )
            } else {
                None
            };
            let check_identity = |current: &Principal| {
                if current.subject != principal.subject
                    || current.realm != principal.realm
                    || current.grants.len() > 128
                {
                    return Err(Error::Unauthorized);
                }
                check(current, &scope)
            };
            let reauthorize = || {
                if let Some(guard) = &pinned {
                    let current = guard
                        .still_valid()
                        .then(|| guard.principal())
                        .ok_or(Error::Unauthorized)?;
                    check_identity(current)
                } else {
                    check_identity(&self.authenticate(credential)?)
                }
            };
            if pinned.is_some() {
                reauthorize()?;
            }
            let boundary = self.publication.ok_or(Error::Unavailable)?;
            return Ok(ResponseV1::Publication(publication::execute(
                self.store,
                boundary,
                &scope,
                &principal.subject,
                request,
                self.allow_self_publication,
                reauthorize,
            )?));
        }
        if matches!(
            &operation,
            Operation::Evaluator(..)
                | Operation::Waiver(..)
                | Operation::Contract(..)
                | Operation::Pack(..)
        ) {
            let pin_required = !matches!(&operation, Operation::Pack(kind, _) if kind.read_only())
                && !matches!(
                    &operation,
                    Operation::Evaluator(EvaluatorOperation::Inspect, _)
                        | Operation::Waiver(
                            WaiverOperation::Inspect | WaiverOperation::Validate,
                            _
                        )
                        | Operation::Contract(
                            ContractOperation::Browse
                                | ContractOperation::Inspect
                                | ContractOperation::ValidateSchema
                                | ContractOperation::ValidateExample
                                | ContractOperation::Preview
                                | ContractOperation::Recover,
                            _,
                        )
                );
            let pinned = if pin_required {
                Some(
                    self.authority
                        .and_then(|authority| authority.pin(credential))
                        .ok_or(Error::Unauthorized)?,
                )
            } else {
                None
            };
            let check_identity = |current: &Principal| {
                if current.subject != principal.subject
                    || current.realm != principal.realm
                    || current.grants.len() > 128
                {
                    return Err(Error::Unauthorized);
                }
                authorize_resource(current, &scope, &operation, self.allow_self_publication)
            };
            let reauthorize = || {
                if let Some(guard) = &pinned {
                    let current = guard
                        .still_valid()
                        .then(|| guard.principal())
                        .ok_or(Error::Unauthorized)?;
                    check_identity(current)
                } else {
                    check_identity(&self.authenticate(credential)?)
                }
            };
            if pin_required {
                reauthorize()?;
            }
            let call = LifecycleCall {
                store: self.store,
                scope: &scope,
                subject: &principal.subject,
                reauthorize: &reauthorize,
            };
            return match &operation {
                Operation::Evaluator(kind, fields) => self
                    .evaluator
                    .ok_or(Error::Unavailable)?
                    .execute(&call, *kind, fields.clone())
                    .map(ResponseV1::Evaluator),
                Operation::Pack(kind, fields) => self
                    .packs
                    .ok_or(Error::Unavailable)?
                    .execute(&call, *kind, fields.clone())
                    .map(ResponseV1::Pack),
                Operation::Contract(kind, fields) => self
                    .contracts
                    .ok_or(Error::Unavailable)?
                    .execute(
                        &contracts::ContractCall {
                            operation: *kind,
                            scope: &scope,
                            subject: &principal.subject,
                            reauthorize: &reauthorize,
                        },
                        *kind,
                        fields.clone(),
                    )
                    .map(ResponseV1::Contract),
                Operation::Waiver(kind, fields) => self
                    .waiver
                    .ok_or(Error::Unavailable)?
                    .execute(&call, *kind, fields.clone())
                    .map(ResponseV1::Waiver),
                _ => Err(Error::InvalidRequest),
            };
        }
        Ok(match operation {
            Operation::Publication(_)
            | Operation::Evaluator(..)
            | Operation::Waiver(..)
            | Operation::Contract(..)
            | Operation::Pack(..) => {
                return Err(Error::Unavailable);
            }
            Operation::CredentialMetadata => {
                let owner = self.authority.ok_or(Error::Unavailable)?;
                ResponseV1::Metadata(
                    owner
                        .credential_metadata(credential)
                        .ok_or(Error::Unavailable)?,
                )
            }
            Operation::Audit(kind, fields) => {
                let guard = self
                    .authority
                    .and_then(|authority| authority.pin(credential))
                    .ok_or(Error::Unauthorized)?;
                authorize_resource(
                    guard.principal(),
                    &scope,
                    &Operation::Audit(kind, writ_kernel::json::Map::new()),
                    self.allow_self_publication,
                )?;
                if guard.principal().subject != principal.subject || !guard.still_valid() {
                    return Err(Error::Unauthorized);
                }
                let mut value = self
                    .audit
                    .ok_or(Error::Unavailable)?
                    .query(&scope, kind, fields)?;
                if matches!(
                    kind,
                    audit::AuditOperation::Transition | audit::AuditOperation::TransitionAttempt
                ) {
                    let claims = self
                        .records
                        .map(|records| {
                            records.criterion_claims(
                                &scope,
                                &value,
                                kind == audit::AuditOperation::TransitionAttempt,
                            )
                        })
                        .transpose()?
                        .unwrap_or(Value::Null);
                    let Value::Obj(ref mut event) = value else {
                        return Err(Error::Unavailable);
                    };
                    event.insert("acceptance_record_claims".into(), claims);
                }
                if !guard.still_valid() {
                    return Err(Error::Unauthorized);
                }
                ResponseV1::Audit(value)
            }
            Operation::Mutation(mutation) => {
                let reauthorize = || {
                    let current = self.authenticate(credential)?;
                    if current.subject != principal.subject || current.realm != principal.realm {
                        return Err(Error::Unauthorized);
                    }
                    contract_author(&current, &scope)
                };
                ResponseV1::Mutation(self.store.mutate(
                    &scope,
                    &principal.subject,
                    mutation,
                    &binding,
                    reauthorize,
                )?)
            }
            Operation::MemoryReceipt(action) => {
                let guard = _identity_guard.ok_or(Error::Unauthorized)?;
                ResponseV1::Metadata(
                    self.memory_lifecycle
                        .ok_or(Error::Unavailable)?
                        .receipt(&scope, guard, action)?,
                )
            }
            Operation::MemoryCapture(request) => {
                let guard = _identity_guard.ok_or(Error::Unauthorized)?;
                ResponseV1::Metadata(
                    self.memory_lifecycle
                        .ok_or(Error::Unavailable)?
                        .capture(&scope, guard, request)?,
                )
            }
            Operation::MemoryCorrection(request) => {
                let guard = _identity_guard.ok_or(Error::Unauthorized)?;
                ResponseV1::Metadata(
                    self.memory_lifecycle
                        .ok_or(Error::Unavailable)?
                        .correction(&scope, guard, request)?,
                )
            }
            Operation::MemoryRemoval(request) => {
                let guard = _identity_guard.ok_or(Error::Unauthorized)?;
                ResponseV1::Metadata(
                    self.memory_lifecycle
                        .ok_or(Error::Unavailable)?
                        .removal(&scope, guard, request)?,
                )
            }
            Operation::MemoryVisibility(request) => {
                let guard = _identity_guard.ok_or(Error::Unauthorized)?;
                ResponseV1::Metadata(
                    self.memory_lifecycle
                        .ok_or(Error::Unavailable)?
                        .visibility(&scope, guard, request)?,
                )
            }
            Operation::ApprovalChannel => ResponseV1::Metadata(
                self.approval_channel
                    .ok_or(Error::Unavailable)?
                    .landing(&scope, _identity_guard.ok_or(Error::Unauthorized)?)?,
            ),
            Operation::Metrics { window } => {
                ResponseV1::Metadata(self.operations.ok_or(Error::Unavailable)?.metrics(
                    &scope,
                    _identity_guard.ok_or(Error::Unauthorized)?,
                    window,
                )?)
            }
            Operation::Warnings {
                class,
                after,
                snapshot,
            } => ResponseV1::Metadata(self.operations.ok_or(Error::Unavailable)?.warnings(
                &scope,
                _identity_guard.ok_or(Error::Unauthorized)?,
                class.as_deref(),
                after.as_deref(),
                snapshot.as_deref(),
            )?),
            Operation::SecurityPosture(installation, offset, snapshot) => {
                let guard = _identity_guard.ok_or(Error::Unauthorized)?;
                if !guard.installation_admin(&scope, &installation) {
                    return Err(Error::NotFound);
                }
                ResponseV1::Metadata(self.operations.ok_or(Error::Unavailable)?.posture(
                    &scope,
                    guard,
                    &installation,
                    offset,
                    snapshot.as_deref(),
                )?)
            }
            Operation::Diagnostics => {
                let health = self
                    .operations
                    .ok_or(Error::Unavailable)?
                    .health(&scope, _identity_guard.ok_or(Error::Unauthorized)?)?;
                // Return only the defined component names and enumerated states, even if a diagnostic source gains free-text fields.
                let mut checks = Vec::new();
                for component in health
                    .get("components")
                    .and_then(Value::as_arr)
                    .ok_or(Error::Unavailable)?
                {
                    let name = component
                        .get("component")
                        .and_then(Value::as_str)
                        .ok_or(Error::Unavailable)?;
                    let status = component
                        .get("status")
                        .and_then(Value::as_str)
                        .ok_or(Error::Unavailable)?;
                    if !matches!(name, "kernel" | "broker" | "adapters" | "indexes" | "graph")
                        || !matches!(status, "HEALTHY" | "UNAVAILABLE" | "DEGRADED" | "UNKNOWN")
                    {
                        return Err(Error::Unavailable);
                    }
                    checks.push(json::obj([
                        ("component", json::s(name)),
                        ("status", json::s(status)),
                    ]));
                }
                ResponseV1::Metadata(json::obj([
                    ("contract", json::s("writ-component-diagnostics/1")),
                    ("checks", Value::Arr(checks)),
                ]))
            }
            Operation::AdapterCoverage(adapter, after, snapshot) => {
                ResponseV1::Metadata(self.operations.ok_or(Error::Unavailable)?.coverage(
                    &scope,
                    _identity_guard.ok_or(Error::Unauthorized)?,
                    &adapter,
                    after,
                    snapshot.as_deref(),
                )?)
            }
            Operation::ComponentHealth => ResponseV1::Metadata(
                self.operations
                    .ok_or(Error::Unavailable)?
                    .health(&scope, _identity_guard.ok_or(Error::Unauthorized)?)?,
            ),
            Operation::Search { term, limit } => ResponseV1::Metadata(self.search(
                &scope,
                _identity_guard.ok_or(Error::Unauthorized)?,
                &term,
                limit,
            )?),
            Operation::InstallationLogging(request) => {
                let guard = _identity_guard.ok_or(Error::Unauthorized)?;
                if !guard.installation_admin(&scope, &request.installation) {
                    return Err(Error::NotFound);
                }
                ResponseV1::Metadata(
                    self.logging
                        .ok_or(Error::Unavailable)?
                        .execute(&scope, guard, request)?,
                )
            }
            Operation::GrantHistory { after, through } => {
                let guard = _identity_guard.ok_or(Error::Unauthorized)?;
                ResponseV1::Metadata(guard.grant_history(&scope, after, through)?)
            }
            Operation::KnowledgeLifecycle(request) => {
                let guard = _identity_guard.ok_or(Error::Unauthorized)?;
                ResponseV1::Metadata(
                    self.knowledge_lifecycle
                        .ok_or(Error::Unavailable)?
                        .execute(&scope, guard, request)?,
                )
            }
            Operation::KnowledgeHealth(request) => {
                let guard = _identity_guard.ok_or(Error::Unauthorized)?;
                ResponseV1::Metadata(
                    self.knowledge_health
                        .ok_or(Error::Unavailable)?
                        .execute(&scope, guard, request)?,
                )
            }
            Operation::KnowledgeImport(request) => {
                let guard = _identity_guard.ok_or(Error::Unauthorized)?;
                ResponseV1::Metadata(
                    self.imports
                        .ok_or(Error::Unavailable)?
                        .execute(&scope, guard, request)?,
                )
            }
            Operation::KnowledgeMetadata(request) => {
                let guard = _identity_guard.ok_or(Error::Unauthorized)?;
                ResponseV1::Metadata(
                    self.source_metadata
                        .ok_or(Error::Unavailable)?
                        .execute(&scope, guard, request)?,
                )
            }
            Operation::KnowledgeBrowse(request) => {
                _identity_guard.ok_or(Error::Unauthorized)?;
                ResponseV1::Metadata(
                    self.knowledge
                        .ok_or(Error::Unavailable)?
                        .browse(&scope, request)?,
                )
            }
            Operation::DoctrineEdges(job, node, limit) => {
                let guard = _identity_guard.ok_or(Error::Unauthorized)?;
                let result = self
                    .knowledge
                    .ok_or(Error::Unavailable)?
                    .doctrine_edges(&scope, &job, &node, limit)?;
                if !guard.still_valid() {
                    return Err(Error::Unauthorized);
                }
                ResponseV1::Metadata(result)
            }
            Operation::KnowledgeProvenance(page) => {
                _identity_guard.ok_or(Error::Unauthorized)?;
                ResponseV1::Metadata(
                    self.knowledge
                        .ok_or(Error::Unavailable)?
                        .provenance(&scope, page)?,
                )
            }
            Operation::KnowledgeInspect(query, page) => {
                _identity_guard.ok_or(Error::Unauthorized)?;
                ResponseV1::Metadata(
                    self.knowledge
                        .ok_or(Error::Unavailable)?
                        .inspect_candidates(&scope, &query, page)?,
                )
            }
            Operation::KnowledgeSearch(query) => {
                if !self.authority.is_some_and(|owner| owner.pin_requests()) {
                    return Err(Error::Unauthorized);
                }
                ResponseV1::Metadata(
                    self.knowledge
                        .ok_or(Error::Unavailable)?
                        .read(&scope, &query, false)?,
                )
            }
            Operation::MemoryGraph(request) => {
                let guard = _identity_guard.ok_or(Error::Unauthorized)?;
                ResponseV1::Metadata(
                    self.memory_graph
                        .ok_or(Error::Unavailable)?
                        .neighborhood(&scope, guard, request)?,
                )
            }
            Operation::Memory(query) => {
                if !self.authority.is_some_and(|owner| owner.pin_requests()) {
                    return Err(Error::Unauthorized);
                }
                ResponseV1::Metadata(self.memory.ok_or(Error::Unavailable)?.read(&scope, query)?)
            }
            Operation::Get(draft) => {
                ResponseV1::Version(self.store.get(&scope, &draft)?.try_into()?)
            }
            Operation::History { id, after, limit } => {
                let history = self.store.history(&scope, &id, after, limit)?;
                ResponseV1::History {
                    versions: history.versions,
                    next: history.next,
                }
            }
            Operation::Validate(draft) => ResponseV1::Validation(evaluation::validate(
                &scope,
                &self.store.get(&scope, &draft)?.candidate,
            )?),
            Operation::Simulate { draft, corpus } => ResponseV1::Simulation(evaluation::simulate(
                &scope,
                &self.store.get(&scope, &draft)?.candidate,
                &corpus,
            )?),
            Operation::CompareActive(draft, corpus) => ResponseV1::Comparison(comparison::active(
                &scope,
                self.publication.ok_or(Error::Unavailable)?,
                &self.store.get(&scope, &draft)?.candidate,
                &corpus,
            )?),
            Operation::CompareRecorded(draft, ids) => ResponseV1::Comparison(comparison::recorded(
                &scope,
                self.publication.ok_or(Error::Unavailable)?,
                self.records.ok_or(Error::Unavailable)?,
                &self.store.get(&scope, &draft)?.candidate,
                &ids,
            )?),
            Operation::Compare {
                before,
                after,
                corpus,
            } => ResponseV1::Comparison(evaluation::compare(
                &scope,
                &self.store.get(&scope, &before)?.candidate,
                &self.store.get(&scope, &after)?.candidate,
                &corpus,
            )?),
        })
    }
}

fn authenticate(authority: Option<&dyn Authenticator>, credential: &[u8]) -> Result<Principal> {
    if credential.is_empty() || credential.len() > MAX_CREDENTIAL {
        return Err(Error::Unauthorized);
    }
    let principal = authority
        .and_then(|authority| authority.authenticate(credential))
        .ok_or(Error::Unauthorized)?;
    if !matches!(
        principal.realm,
        Realm::Management | Realm::ManagementService
    ) || !valid_label(&principal.subject)
    {
        return Err(Error::Unauthorized);
    }
    if principal.grants.len() > 128 {
        return Err(Error::Unauthorized);
    }
    Ok(principal)
}

fn policy_reader(principal: &Principal, scope: &Scope) -> Result<()> {
    if principal.realm == Realm::Management
        && principal.grants.iter().any(|grant| {
            grant.scope == *scope
                && matches!(
                    grant.role,
                    Role::Viewer | Role::PolicyAuthor | Role::Publisher
                )
        })
    {
        Ok(())
    } else {
        Err(Error::NotFound)
    }
}

fn publication_reader_or_publisher(
    request: &PublicationRequest,
) -> fn(&Principal, &Scope) -> Result<()> {
    match request {
        PublicationRequest::Lifecycle { .. } => policy_reader,
        PublicationRequest::History { .. } => |principal, scope| authorize(principal, scope, false),
        _ => publisher,
    }
}

fn authorize_resource(
    principal: &Principal,
    scope: &Scope,
    operation: &wire::Operation,
    allow_self_publication: bool,
) -> Result<()> {
    use wire::Operation;
    match operation {
        Operation::Publication(request) => {
            publication_reader_or_publisher(request)(principal, scope)
        }
        Operation::Evaluator(EvaluatorOperation::Inspect, _)
        | Operation::Waiver(WaiverOperation::Inspect | WaiverOperation::Validate, _) => {
            authorize(principal, scope, false)
        }
        Operation::Evaluator(..) => publisher(principal, scope),
        Operation::Pack(PackOperation::Run | PackOperation::Result, _) => {
            authorize_viewer(principal, scope)
        }
        Operation::Pack(
            PackOperation::Verify
            | PackOperation::Inspect
            | PackOperation::History
            | PackOperation::Preview,
            _,
        ) if principal.realm == Realm::Management
            && principal
                .grants
                .iter()
                .any(|grant| grant.scope == *scope && grant.role == Role::IntegrationAdmin) =>
        {
            Ok(())
        }
        Operation::Pack(
            PackOperation::Verify | PackOperation::Inspect | PackOperation::History,
            _,
        ) if principal.realm == Realm::Management => authorize(principal, scope, false),
        Operation::Pack(..) => publisher(principal, scope),
        Operation::Contract(
            ContractOperation::Browse
            | ContractOperation::Inspect
            | ContractOperation::ValidateSchema
            | ContractOperation::ValidateExample,
            _,
        ) => authorize(principal, scope, false),
        Operation::Contract(ContractOperation::Create, _) => contract_author(principal, scope),
        Operation::Contract(ContractOperation::Recover, _) => {
            contract_author(principal, scope).or_else(|_| publisher(principal, scope))
        }
        Operation::Contract(_, fields) => {
            publisher(principal, scope)?;
            if fields
                .get("acknowledge_self_publication")
                .and_then(Value::as_bool)
                == Some(true)
                && !allow_self_publication
            {
                return Err(Error::Unauthorized);
            }
            Ok(())
        }
        Operation::Waiver(..) => {
            if principal.realm == Realm::Management
                && principal
                    .grants
                    .iter()
                    .any(|grant| grant.scope == *scope && grant.role == Role::WaiverOperator)
            {
                Ok(())
            } else {
                Err(Error::NotFound)
            }
        }
        Operation::KnowledgeLifecycle(request) => {
            let allowed = |role| match request.operation.as_str() {
                "knowledge.source.deletion_audit" | "knowledge.source.erasure_readback" => {
                    role == Role::SecurityAuditor
                }
                "knowledge.source.inspect" => {
                    matches!(role, Role::KnowledgeCurator | Role::Operator)
                }
                "knowledge.source.reindex"
                | "knowledge.reindex.run"
                | "knowledge.reindex.cancel"
                | "knowledge.reindex.status" => role == Role::Operator,
                _ => role == Role::KnowledgeCurator,
            };
            if principal.realm == Realm::Management
                && principal
                    .grants
                    .iter()
                    .any(|g| g.scope == *scope && allowed(g.role))
            {
                Ok(())
            } else {
                Err(Error::NotFound)
            }
        }
        Operation::KnowledgeImport(req) if req.operation.starts_with("knowledge.refresh.") => {
            if principal.realm == Realm::Management
                && principal
                    .grants
                    .iter()
                    .any(|g| g.scope == *scope && g.role == Role::Operator)
            {
                Ok(())
            } else {
                Err(Error::NotFound)
            }
        }
        Operation::KnowledgeMetadata(_)
        | Operation::KnowledgeImport(_)
        | Operation::KnowledgeHealth(_) => {
            if principal.realm == Realm::Management
                && principal
                    .grants
                    .iter()
                    .any(|grant| grant.scope == *scope && grant.role == Role::KnowledgeCurator)
            {
                Ok(())
            } else {
                Err(Error::NotFound)
            }
        }
        Operation::MemoryReceipt(_)
        | Operation::MemoryVisibility(_)
        | Operation::MemoryRemoval(_)
        | Operation::MemoryCapture(_)
        | Operation::MemoryCorrection(_) => {
            if principal.realm == Realm::Management
                && principal
                    .grants
                    .iter()
                    .any(|grant| grant.scope == *scope && grant.role == Role::MemorySteward)
            {
                Ok(())
            } else {
                Err(Error::NotFound)
            }
        }
        Operation::DoctrineEdges(..)
        | Operation::KnowledgeProvenance(_)
        | Operation::KnowledgeSearch(_)
        | Operation::KnowledgeInspect(..)
        | Operation::KnowledgeBrowse(_)
        | Operation::Memory(_)
        | Operation::MemoryGraph(_) => authorize_viewer(principal, scope),
        Operation::Diagnostics => {
            if principal.realm == Realm::Management
                && principal
                    .grants
                    .iter()
                    .any(|g| g.scope == *scope && g.role == Role::Operator)
            {
                Ok(())
            } else {
                Err(Error::NotFound)
            }
        }
        Operation::AdapterCoverage(..)
            if principal.realm == Realm::Management
                && principal
                    .grants
                    .iter()
                    .any(|g| g.scope == *scope && g.role == Role::IntegrationAdmin) =>
        {
            Ok(())
        }
        Operation::ApprovalChannel
        | Operation::AdapterCoverage(..)
        | Operation::ComponentHealth
        | Operation::Metrics { .. }
        | Operation::Warnings { .. } => authorize_viewer(principal, scope),
        Operation::Search { .. } => {
            if principal.realm == Realm::Management
                && principal.grants.iter().any(|g| g.scope == *scope)
            {
                Ok(())
            } else {
                Err(Error::NotFound)
            }
        }
        Operation::InstallationLogging(_) | Operation::SecurityPosture(..) => {
            if principal.realm == Realm::Management {
                Ok(())
            } else {
                Err(Error::NotFound)
            }
        }
        Operation::GrantHistory { .. } => {
            if principal.realm == Realm::Management
                && principal
                    .grants
                    .iter()
                    .any(|grant| grant.scope == *scope && grant.role == Role::SecurityAuditor)
            {
                Ok(())
            } else {
                Err(Error::NotFound)
            }
        }
        Operation::CredentialMetadata => policy_reader(principal, scope),
        Operation::Audit(audit::AuditOperation::Export | audit::AuditOperation::Verify, _) => {
            if principal.realm == Realm::Management
                && principal
                    .grants
                    .iter()
                    .any(|g| g.scope == *scope && g.role == Role::SecurityAuditor)
            {
                Ok(())
            } else {
                Err(Error::NotFound)
            }
        }
        Operation::Audit(..) => authorize_audit(principal, scope),
        Operation::Get(_) | Operation::History { .. } => authorize(principal, scope, false),
        Operation::Mutation(_)
        | Operation::Validate(_)
        | Operation::Simulate { .. }
        | Operation::CompareActive(..)
        | Operation::CompareRecorded(..)
        | Operation::Compare { .. } => contract_author(principal, scope),
    }
}

fn authorize_viewer(principal: &Principal, scope: &Scope) -> Result<()> {
    if principal.realm == Realm::Management
        && principal.grants.iter().any(|grant| {
            grant.scope == *scope && matches!(grant.role, Role::Viewer | Role::Operator)
        })
    {
        Ok(())
    } else {
        Err(Error::NotFound)
    }
}

fn authorize(principal: &Principal, scope: &Scope, author: bool) -> Result<()> {
    if principal.grants.iter().any(|grant| {
        grant.scope == *scope
            && !matches!(
                grant.role,
                Role::MemorySteward | Role::KnowledgeCurator | Role::IntegrationAdmin
            )
            && (!author || grant.role == Role::PolicyAuthor)
    }) {
        Ok(())
    } else {
        Err(Error::NotFound)
    }
}

fn authorize_audit(principal: &Principal, scope: &Scope) -> Result<()> {
    if principal.realm == Realm::Management
        && principal
            .grants
            .iter()
            .any(|g| g.scope == *scope && matches!(g.role, Role::SecurityAuditor | Role::Viewer))
    {
        Ok(())
    } else {
        Err(Error::NotFound)
    }
}

fn contract_author(principal: &Principal, scope: &Scope) -> Result<()> {
    if principal.realm == Realm::Management && writ_kernel::ids::is_id(&principal.subject) {
        authorize(principal, scope, true)
    } else {
        Err(Error::NotFound)
    }
}

fn publisher(principal: &Principal, scope: &Scope) -> Result<()> {
    if principal.realm == Realm::Management
        && writ_kernel::ids::is_id(&principal.subject)
        && principal
            .grants
            .iter()
            .any(|grant| grant.scope == *scope && grant.role == Role::Publisher)
    {
        Ok(())
    } else {
        Err(Error::NotFound)
    }
}
