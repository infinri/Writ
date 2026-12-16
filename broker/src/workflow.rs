//! The transition service (M3-05; D-036; ADR-0008 APPROVED IN PRINCIPLE;
//! acceptance-gate-integrity sections 1 and 2; INV-32..INV-40;
//! m1/fixtures/transition/SCENARIOS.md with the production differences below).
//!
//! **One writer of workflow state (INV-32).** Workflow state and revision
//! change only through [`Broker::promote`] (protected and unprotected
//! transitions) and the authenticated administrative operations of
//! [`Broker::administer`]; the store exposes no other write.
//!
//! **Promotion** ([`Broker::promote`]), one broker operation under a shared
//! hold of the policy gate (D-036 item 2; no client-held promotion permit).
//! Exact stage order (D-038 items 2 to 5); the first stage that refuses
//! decides the answer:
//!
//! 1. Trusted time is observed (floor persisted; `TIME_UNAVAILABLE`). The
//!    request must be a `workflow.transition` (`REQUEST_SCOPE_MISMATCH`).
//! 2. **Durable receipt lookup, replay first** (D-036 item 2, M1 promote
//!    step 1): an existing promotion receipt for (tenant, idempotency key)
//!    is answered before anything is re-evaluated. The identical sealed
//!    request replays its durable receipt whatever the workflow's current
//!    revision (so a retry after an unknown commit outcome recovers from
//!    durable state); any other request with the key is
//!    `IDEMPOTENCY_CONFLICT`. This is a storage read: if it fails the answer
//!    is `LEDGER_UNAVAILABLE` (a read, so [`Promotion::failure`] is `None`),
//!    before any decision, even for a request the policy would refuse;
//!    nothing changes and nothing is consumed.
//! 3. The resource must be a well-formed workflow id inside the request's own
//!    tenant and project (`REQUEST_SCOPE_MISMATCH` otherwise, including a
//!    resource naming another tenant or project). The stored workflow is read
//!    keyed by the request's tenant and project (a storage failure is
//!    `LEDGER_UNAVAILABLE`); none is `WORKFLOW_UNKNOWN`, so another tenant's
//!    workflow is indistinguishable from a missing one and is never probed
//!    (D-038 item 3, `sc-27`).
//! 4. The request is re-decided at use time through `writ-kernel` at the
//!    trusted stored revision (protection classification, binding structure,
//!    approval requirement). A stale expected revision is `REVISION_CONFLICT`
//!    ([`ConflictStage::UseTimeDecision`]; the kernel's
//!    `STATE_REVISION_CONFLICT`, normalized here only, D-038 item 2); every
//!    other decision refusal keeps its code. `require_approval` without a
//!    grant is `APPROVAL_REQUIRED`; a grant is consumed in the promotion
//!    transaction.
//! 5. For a protected transition, outside any transaction: the record is
//!    read by id from the trusted [`AcceptanceRecordSource`] (never from the
//!    request) and verified ([`crate::acceptance::verify_record`]: MAC,
//!    projection, mode; the record must carry the requested id); each
//!    attestation the record requires is read from the [`AttestationSource`]
//!    and verified; the [`SnapshotStore`] must confirm the record's snapshot
//!    id and digest (`ARTIFACT_INTEGRITY_UNAVAILABLE`,
//!    `ARTIFACT_INTEGRITY_VIOLATION`, INV-40); only then must the request's
//!    acceptance attributes equal the record (`PERMIT_BINDING_MISMATCH`), so
//!    integrity is decided before the binding (D-038 item 4, `sc-26`). These
//!    are immutable, authenticated inputs; everything mutable is checked
//!    inside the transaction.
//! 6. The workflow lock and the per-key lock are taken (lock order: gate,
//!    workflow lock, key lock, transaction), then the fenced `promote`
//!    transaction ([`WorkflowLedger::promote`]): an existing promotion receipt
//!    for the key replays (same request fingerprint) or is
//!    `IDEMPOTENCY_CONFLICT`; the stored workflow must still be in
//!    `from_state` at the expected revision (`REVISION_CONFLICT`,
//!    [`ConflictStage::Transaction`]: a change committed between the use-time
//!    decision and this transaction); for a protected transition the
//!    project's active acceptance policy must exist
//!    (`ACCEPTANCE_POLICY_UNAVAILABLE`) and be the one the authorization
//!    bundle's protection names (`POLICY_DEPENDENCY_MISMATCH`), then
//!    [`crate::acceptance::check_use`] runs on the stored state (kernel check,
//!    replay of the record ledger-wide, registry, revocation, attestation
//!    binding, freshness and single use, and for a `/2` record every human
//!    criterion's signoff with the I-5 checks on the signoff rows, their
//!    revocation, the signer's subject, credential, enrollment and roles and
//!    the stored promotion contexts read in this transaction, against this
//!    promotion's requester and agent; M4-06); a grant is checked and consumed
//!    like T-reserve. Then, atomically: state, revision + 1, last promotion,
//!    consumed record, consumed attestations, consumed signoffs, promotion
//!    receipt `promotion:<workflow_id>:<revision>`, a `promote` workflow event
//!    and the promotion's I-8 `ledger_sequence` row. An identical retry
//!    replays its receipt (stage 2) before any signoff is re-read.
//!    If the transaction cannot run the answer is `LEDGER_UNAVAILABLE` with
//!    its [`TxFailure`]: a begin or body failure committed nothing; a failed
//!    commit has an unknown outcome (below).
//! 7. A refusal is audited after the answer (below); a failed audit write
//!    never changes the answer and never authorizes.
//!
//! The revision-conflict code is one (`REVISION_CONFLICT`) whichever check
//! detects it; [`Refusal::diagnostic`] names the stage for operators only.
//! Concurrent promotions of one workflow with distinct keys commit exactly
//! once; the others are `REVISION_CONFLICT` at either stage. Under a partial
//! storage outage in which only transactions fail (C4), stages 1 to 5 answer
//! as with storage up and an otherwise valid promotion is
//! `LEDGER_UNAVAILABLE` at stage 6 with no progress.
//!
//! An identical retry replays the durable receipt; a changed request with the
//! key is `IDEMPOTENCY_CONFLICT`; a consumed record or attestation can never
//! satisfy another promotion. A failed commit has an unknown outcome
//! ([`crate::store::TxFailure::outcome_unknown`]); the caller recovers by
//! retrying the same request, which reads the durable state (replay if it
//! committed, a fresh evaluation if it did not); nothing assumes it did not
//! commit.
//!
//! **Administration** ([`Broker::administer`], D-036 item 5): workflow
//! creation, artifact update, acceptance-policy activation, evaluator
//! registration and revocation. Each is authorized for its tenant and project
//! by a [`WorkflowAuthority`] (no production implementation: M3 interfaces
//! and test authorities are not completed production authentication), takes
//! the policy gate **exclusively** (so it waits for every in-flight
//! promotion and execution and cannot slip between a check and its use), and
//! is one fenced transaction that also records an `admin_events` row with
//! the operator's provenance. Creation never starts in a protected state or
//! the target of a protected edge, and starts at revision 0; an artifact
//! update must be confirmed by the [`SnapshotStore`] and increments the
//! revision (invalidating every record bound to the old revision or
//! artifact); no administrative operation changes a workflow's state.
//! Acceptance-policy activation replaces the project's requirement set and
//! effect prerequisites; records bound to another policy then fail the
//! kernel's policy binding.
//!
//! **Signoff requests** ([`Broker::request_signoff`], X7): the stored
//! promotion context of a signoff. A sealed `workflow.transition` request
//! naming a `/2` record (read by id from the trusted source and verified) is
//! stored, for each signoff id of a human criterion, as a [`SignoffRequest`]:
//! signoff id, record, criterion, workflow, transition, revision, the
//! request's principal (requester) and agent under its verifying adapter, and
//! its fingerprint. It authorizes nothing; the ledger reads every stored
//! context of a signoff id as excluded signers when the signoff is begun,
//! finished and used. Refusals are audited.
//!
//! **Refusal audit:** every refusal is audited in its own transaction after
//! the locks are released; if storage is unavailable that write fails too
//! and the refusal is returned without a durable audit record.
//!
//! **Production differences from M1** (frozen fixtures unchanged; exact
//! M3-08 exceptions): no client-held promotion permit (`PERMIT_MISSING`,
//! `PERMIT_REQUEST_MISMATCH` and `PERMIT_POLICY_STALE` for promotions are
//! replaced by the use-time decision on the sealed request); records come
//! from the trusted source by id with an HMAC (an inline record is never
//! read); client-asserted `reconcile {observed}` is not provided (sc-43,
//! sc-44; D-036 item 3); `activate_policy`, `activate_authorization_bundle`,
//! `update_artifact` and `revoke_evaluator` are operator operations.

use std::collections::{BTreeMap, BTreeSet};

use writ_kernel::contracts::{AcceptanceRequirements, ActionRequest, CurrentState, StateRevision};
use writ_kernel::decision::Policy;
use writ_kernel::json::{self, Digest, Value};
use writ_kernel::time::Timestamp;
use writ_kernel::transition::{check_transition, workflow_id};

use crate::acceptance::{
    check_use_with_quorum, verify_attestation, verify_record, AcceptanceCode, RecordVersion,
    SignoffUse, UseContext, VerifiedAttestation, VerifiedRecord,
};
use crate::approval_store::{CeremonyBegin, CeremonyFinish, CeremonyOp, CeremonyOutcome};
use crate::authorize::{authorize, Authorized};
use crate::clock::{EffectiveClock, ObservedTime};
use crate::contracts::RegistryEntry;
use crate::effects::EffectAdapter;
use crate::evaluator_publication::{
    EvaluatorDependencies, EvaluatorIntent, EvaluatorPublication, EvaluatorPublisher,
};
use crate::execute::Broker;
use crate::grants::{GrantLabel, ReserveRequest};
use crate::human::SubjectId;
use crate::ingress::{VerifiedRequest, WaiverTransition};
use crate::keys::{AcceptanceKeyRing, KeyStatus, MaterialDigest, RunnerKeyRing};
use crate::refusal::{ConflictStage, Refusal};
use crate::store::{ExecuteLedger, LedgerStore, StoreError, TxFailure, TxStage};
use crate::waiver::{WaiverBinding, WaiverPolicyGuard, WaiverRequest};
use crate::waiver_lifecycle::{WaiverChallenge, WaiverLedger};

/// The action kind of a promotion.
pub const TRANSITION_KIND: &str = "workflow.transition";

/// A trusted source could not be consulted (fail closed).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct SourceUnavailable;

/// Authoritative context used to select the current evaluation attempt. Record and
/// attempt identifiers supplied by the request are deliberately absent.
pub struct AttemptScope<'a> {
    /// Tenant, project and workflow.
    pub workflow: &'a WorkflowKey,
    /// Workflow's current task.
    pub task_id: &'a str,
    /// Current workflow revision.
    pub revision: i64,
    /// Immutable artifact identity.
    pub artifact_snapshot_id: &'a str,
    /// Immutable artifact digest.
    pub artifact_digest: &'a str,
    /// Transition source.
    pub from_state: &'a str,
    /// Transition target.
    pub to_state: &'a str,
    /// Verified protection policy's acceptance dependency.
    pub policy_sha: &'a str,
}

/// A final, complete attempt. Its source must pin the current selection and
/// immutable membership until the guard is dropped after the transaction.
pub trait CurrentAttempt {
    /// Selected acceptance record.
    fn record_id(&self) -> &str;
    /// Digest of the complete signed record envelope.
    fn record_digest(&self) -> &Digest;
    /// Selected evaluation attempt.
    fn attempt_id(&self) -> &str;
    /// Every contribution in the finalized attempt, including adverse outcomes.
    fn members(&self) -> &BTreeMap<String, Digest>;
}

/// Authenticated acceptance records issued by the acceptance service, by id
/// (D-036 item 1). No production implementation (M4/M6).
pub trait AcceptanceRecordSource: Sync {
    /// The authenticated record document `record_id` of the tenant and
    /// project, `None` when there is none.
    fn record(
        &self,
        tenant_id: &str,
        project_id: &str,
        record_id: &str,
    ) -> Result<Option<Value>, SourceUnavailable>;

    /// Pin the authoritative attempt for a context. A legacy source cannot
    /// supply quorum evidence. Implementations must not re-enter the ledger.
    fn current_attempt(
        &self,
        _scope: &AttemptScope<'_>,
    ) -> Result<Option<Box<dyn CurrentAttempt + '_>>, SourceUnavailable> {
        Err(SourceUnavailable)
    }
}

/// Runner attestations by id (D-033 item 4; the runner is M3-07).
pub trait AttestationSource: Sync {
    /// The attestation document `attestation_id`, `None` when there is none.
    fn attestation(
        &self,
        tenant_id: &str,
        project_id: &str,
        attestation_id: &str,
    ) -> Result<Option<Value>, SourceUnavailable>;
}

/// What the immutable snapshot store holds for a snapshot id (INV-40).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SnapshotCheck {
    /// Service-controlled immutable content whose digest is the given one.
    Matches,
    /// Content with another digest.
    Differs,
    /// No such snapshot.
    Unknown,
}

/// The service-controlled immutable snapshot store (INV-40; to be completed
/// with M3-07 and M5): recomputes the digest of the immutable content.
pub trait SnapshotStore: Sync {
    /// Whether `snapshot_id` of the tenant and project holds content with `digest`.
    fn check(
        &self,
        tenant_id: &str,
        project_id: &str,
        snapshot_id: &str,
        digest: &str,
    ) -> Result<SnapshotCheck, SourceUnavailable>;
}

/// Keeps the authorized catalog selection and its verified bytes current until commit.
pub trait EvidenceFence {}

/// Resolver configured by the broker's trusted composition boundary.
pub trait EvidenceCatalog: Sync {
    /// Resolve all digests against the current independently pinned generation.
    /// The guard orders promotion with catalog updates, restore and pin changes.
    fn resolve<'a>(
        &'a self,
        tenant: &str,
        project: &str,
        digests: &[&str],
    ) -> Result<Box<dyn EvidenceFence + 'a>, SourceUnavailable>;
}

/// The trusted inputs of a promotion.
#[derive(Clone, Copy)]
pub struct Trust<'a> {
    /// Acceptance records by id.
    pub records: &'a dyn AcceptanceRecordSource,
    /// Runner attestations by id.
    pub attestations: &'a dyn AttestationSource,
    /// Acceptance-record keys.
    pub record_keys: &'a dyn AcceptanceKeyRing,
    /// Runner attestation keys. In D-052 scopes, use a pinned view independent of the ledger
    /// so the transaction can verify current key material without re-entering storage.
    pub runner_keys: &'a dyn RunnerKeyRing,
    /// Immutable snapshots.
    pub snapshots: &'a dyn SnapshotStore,
}

/// One workflow's identity.
#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub struct WorkflowKey {
    /// Tenant.
    pub tenant_id: String,
    /// Project.
    pub project_id: String,
    /// Workflow id.
    pub workflow_id: String,
}

/// A workflow as stored.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct StoredWorkflow {
    /// Task the workflow belongs to.
    pub task_id: String,
    /// Current state.
    pub state: String,
    /// Current revision.
    pub revision: i64,
    /// Current artifact snapshot id.
    pub artifact_snapshot_id: String,
    /// Current artifact digest.
    pub artifact_digest: String,
    /// The latest protected promotion, if any.
    pub last_promotion: Option<LastPromotion>,
}

/// The broker inputs for a waiver operation on an exact sealed transition (D-053).
pub struct WaiverInvocation<'a> {
    verified: &'a VerifiedRequest,
    request: &'a WaiverRequest,
    disposable_fixture: bool,
}

impl<'a> WaiverInvocation<'a> {
    /// Bind a waiver operation to ordinary sealed ingress.
    pub fn new(verified: &'a VerifiedRequest, request: &'a WaiverRequest) -> Self {
        Self {
            verified,
            request,
            disposable_fixture: false,
        }
    }

    /// Bind a waiver operation to an ingress adapter's waiver-specific resolution.
    pub fn from_transition(transition: &'a WaiverTransition, request: &'a WaiverRequest) -> Self {
        let (verified, disposable_fixture) = transition.for_waiver();
        Self {
            verified,
            request,
            disposable_fixture,
        }
    }
}

/// Configured management authorization and an optional exact finish dispatch.
pub struct WaiverManagement<'a> {
    /// Recheck the authenticated management caller in the owning transaction.
    pub reauthorize: &'a dyn Fn() -> Result<(), Refusal>,
    /// Present on finish to bind the owning receipt to this exact dispatch.
    pub dispatch: Option<&'a Digest>,
}

/// Verified workflow context used by the waiver ledger while the broker holds its fences.
pub struct WaiverIntent<'a> {
    verified: &'a VerifiedRequest,
    governed: bool,
    ingress_keys: Option<&'a dyn crate::keys::KeySource>,
    request: &'a WaiverRequest,
    policy: &'a dyn WaiverPolicyGuard,
    requester: SubjectId,
    agent: Option<SubjectId>,
    now: ObservedTime,
    deadline: Option<Timestamp>,
    workflow: StoredWorkflow,
    authorization_digest: String,
    acceptance_digest: String,
    management: Option<&'a WaiverManagement<'a>>,
    clock: &'a dyn EffectiveClock,
}

impl WaiverIntent<'_> {
    /// Require the owner to match authenticated ingress and both current signed policy dependencies.
    pub fn governed(&self) -> bool {
        self.governed
    }

    /// Key and material identity authenticated by ordinary keyed ingress.
    pub fn current_ingress_key(&self) -> Result<(&crate::keys::KeyId, &MaterialDigest), Refusal> {
        let now = self.recheck_management_time()?;
        let (id, digest) = self
            .verified
            .seal_key()
            .ok_or(Refusal::IngressUnauthenticated)?;
        let source = self.ingress_keys.ok_or(Refusal::IngressUnauthenticated)?;
        match source.key(crate::keys::KeyPurpose::Ingress, id, now) {
            Ok(KeyStatus::Active(key)) if key.digest() == digest => Ok((id, digest)),
            _ => Err(Refusal::IngressUnauthenticated),
        }
    }

    /// Recheck the management caller inside an owning transaction, if configured.
    pub fn reauthorize_management(&self) -> Result<(), Refusal> {
        self.management
            .map_or(Ok(()), |management| (management.reauthorize)())
    }

    /// Whether this operation came through the management dispatch boundary.
    pub fn is_managed(&self) -> bool {
        self.management.is_some()
    }

    /// The exact management dispatch, available for authoritative receipt correlation.
    pub fn management_dispatch(&self) -> Option<&Digest> {
        self.management.and_then(|management| management.dispatch)
    }

    /// Take a stricter time reading without lowering or replacing the persisted floor.
    pub fn recheck_management_time(&self) -> Result<Timestamp, Refusal> {
        let floor = self.now.at();
        if !self.is_managed() && !self.governed {
            return Ok(floor);
        }
        let current = self
            .clock
            .read()
            .map_err(|error| error.refusal())?
            .effective;
        if current < floor {
            return Err(Refusal::TimeUnavailable);
        }
        Ok(current)
    }

    /// Exact requested scope, criterion and reason.
    pub fn request(&self) -> &WaiverRequest {
        self.request
    }

    /// Sealed requester identity under the verifying adapter.
    pub fn requester(&self) -> &SubjectId {
        &self.requester
    }

    /// Sealed agent identity under the verifying adapter, when present.
    pub fn agent(&self) -> Option<&SubjectId> {
        self.agent.as_ref()
    }

    /// Trusted time and persisted floor for this operation.
    pub fn now(&self) -> ObservedTime {
        self.now
    }

    /// The sealed request deadline, when present.
    pub fn deadline(&self) -> Option<Timestamp> {
        self.deadline
    }

    /// The broker's workflow read, for comparison to the transactional read.
    pub fn workflow(&self) -> &StoredWorkflow {
        &self.workflow
    }

    /// Current signed policy selection for transactional verification.
    pub fn policy(&self) -> &dyn WaiverPolicyGuard {
        self.policy
    }

    /// The use-time transition authorization digest held by the broker.
    pub fn workflow_authorization_digest(&self) -> &str {
        &self.authorization_digest
    }

    /// The acceptance dependency declared by the active authorization bundle.
    pub fn acceptance_digest(&self) -> &str {
        &self.acceptance_digest
    }
}

/// The promotion receipt of the latest protected commit (D-019 N-3).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct LastPromotion {
    /// `promotion:<workflow_id>:<revision>`.
    pub receipt_id: String,
    /// The consumed record.
    pub record_id: String,
    /// Promoted snapshot id.
    pub artifact_snapshot_id: String,
    /// Promoted digest.
    pub artifact_digest: String,
    /// Acceptance-policy bundle digest it was accepted under.
    pub acceptance_policy_bundle_sha: String,
    /// Authorization bundle digest it was decided under.
    pub authorization_bundle_sha: String,
}

/// The project's active acceptance policy as stored.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct StoredPolicy {
    /// The trusted requirement set (kernel contract, canonical JSON).
    pub requirements: String,
    /// Effect prerequisites: effect kind to the workflow states it requires.
    pub effect_prerequisites: Vec<(String, Vec<String>)>,
}

/// One registry entry as stored.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct StoredEntry {
    /// The entry document (canonical JSON).
    pub entry: String,
    /// `active` or `revoked`.
    pub revoked: bool,
}

/// What the promotion transaction read, handed to
/// [`PromotionIntent::check`].
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PromotionView {
    /// The workflow (`None`: unknown).
    pub workflow: Option<StoredWorkflow>,
    /// The project's active acceptance policy.
    pub policy: Option<StoredPolicy>,
    /// Registry entries of the evaluators the record names, by evaluator id.
    pub registry: Vec<(String, StoredEntry)>,
    /// Whether the record id was already consumed (ledger-wide).
    pub record_consumed: bool,
    /// Which of the record's attestations were already consumed.
    pub consumed_attestations: BTreeSet<String>,
    /// The stored state of each signoff the record names that exists
    /// (read in the transaction; R8: references until checked).
    pub signoffs: Vec<SignoffUse>,
}

/// A promotion to commit: built only by the broker from a guard-bound
/// authorization and verified trusted inputs.
pub struct PromotionIntent<'a> {
    request: &'a ReserveRequest<'a>,
    key: WorkflowKey,
    from_state: String,
    to_state: String,
    expected_revision: Option<i64>,
    protected: Option<ProtectedInputs<'a>>,
    clock: &'a dyn EffectiveClock,
    deadline: Option<Timestamp>,
    authorization_bundle_sha: &'a str,
    protection_policy_sha: Option<String>,
    now: Timestamp,
    parties: Vec<SubjectId>,
}

struct ProtectedInputs<'a> {
    member_digests: Option<&'a BTreeMap<String, Digest>>,
    record_keys: &'a dyn AcceptanceKeyRing,
    policy_guard: Option<&'a dyn crate::quorum_policy::QuorumPolicyGuard>,
    record: &'a VerifiedRecord,
    attestations: &'a [VerifiedAttestation],
    runner_keys: &'a dyn RunnerKeyRing,
}

/// What the transaction must write after a successful check.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PromotionWrite {
    /// The new revision.
    pub revision: i64,
    /// `promotion:<workflow_id>:<revision>`.
    pub receipt_id: String,
    /// The new last promotion (protected transitions only).
    pub last_promotion: Option<LastPromotion>,
    /// The record to consume (protected only).
    pub record_id: Option<String>,
    /// Attestations to consume.
    pub attestation_ids: Vec<String>,
    /// Signoffs to consume (I-5), single use ledger-wide.
    pub signoff_ids: Vec<String>,
}

impl<'a> PromotionIntent<'a> {
    /// The receipt key, fingerprint and effective grant (as for T-reserve).
    pub fn request(&self) -> &ReserveRequest<'a> {
        self.request
    }

    /// The workflow.
    pub fn key(&self) -> &WorkflowKey {
        &self.key
    }

    /// Source state.
    pub fn from_state(&self) -> &str {
        &self.from_state
    }

    /// Target state.
    pub fn to_state(&self) -> &str {
        &self.to_state
    }

    /// The record id of a protected transition.
    pub fn record_id(&self) -> Option<&str> {
        self.protected
            .as_ref()
            .map(|p| p.record.record().acceptance_record_id.as_str())
    }

    /// The evaluator ids the record names.
    pub fn evaluator_ids(&self) -> Vec<&str> {
        self.protected.as_ref().map_or_else(Vec::new, |p| {
            p.record
                .evaluations()
                .iter()
                .map(|e| e.evaluator_id.as_str())
                .chain(p.record.contribution_bindings().map(|(id, _)| id))
                .collect::<BTreeSet<_>>()
                .into_iter()
                .collect()
        })
    }

    /// Non-secret decision references for the same transaction that consumes the
    /// grant and commits the receipt. Evaluator results remain trust-labelled.
    pub fn promotion_audit(&self) -> Value {
        use writ_kernel::contracts::{CriterionStatus, EvaluatorTrust};
        let mut criteria = Vec::new();
        if let Some(protected) = &self.protected {
            let record = protected.record;
            let by_id: BTreeMap<_, _> = record
                .record()
                .criteria
                .iter()
                .map(|criterion| (criterion.criterion_id.as_str(), criterion))
                .collect();
            // verify_record enforces a one-to-one binding of evaluations to criteria.
            for evaluation in record.evaluations() {
                if let Some(criterion) = by_id.get(evaluation.criterion_id.as_str()) {
                    let trust = match criterion.evaluator_trust {
                        EvaluatorTrust::Mechanical => "M",
                        EvaluatorTrust::Evidence => "E",
                        EvaluatorTrust::Human => "H",
                        EvaluatorTrust::ModelAssisted => "MA",
                        EvaluatorTrust::Untrusted => "U",
                    };
                    let status = match criterion.status {
                        CriterionStatus::Pass => "pass",
                        CriterionStatus::Fail => "fail",
                        CriterionStatus::Unknown => "unknown",
                        CriterionStatus::Stale => "stale",
                        CriterionStatus::Waived => "waived",
                    };
                    criteria.push(json::obj([
                        ("criterion", json::s(&evaluation.criterion_id)),
                        ("evaluation", json::s(&evaluation.evaluation_id)),
                        ("evaluator", json::s(&evaluation.evaluator_id)),
                        ("reported_mandatory", Value::Bool(criterion.mandatory)),
                        ("reported_result", json::s(status)),
                        ("trust", json::s(trust)),
                        (
                            "attestation",
                            evaluation
                                .attestation_id
                                .as_deref()
                                .map_or(Value::Null, json::s),
                        ),
                        (
                            "signoff",
                            evaluation
                                .signoff_id
                                .as_deref()
                                .map_or(Value::Null, json::s),
                        ),
                        (
                            "resolved_evidence",
                            Value::Arr(
                                evaluation
                                    .evidence_digests
                                    .iter()
                                    .map(|d| json::s(d))
                                    .collect(),
                            ),
                        ),
                    ]));
                }
            }
        }
        json::obj([
            ("tenant", json::s(&self.key.tenant_id)),
            ("project", json::s(&self.key.project_id)),
            ("workflow", json::s(&self.key.workflow_id)),
            ("fingerprint", json::s(self.request.fingerprint())),
            ("record", self.record_id().map_or(Value::Null, json::s)),
            (
                "authorization_policy",
                json::s(self.authorization_bundle_sha),
            ),
            (
                "grant_sha256",
                self.request.grant_label().map_or(Value::Null, |g| {
                    json::s(Digest::of_bytes(g.as_bytes()).as_str())
                }),
            ),
            ("criteria", Value::Arr(criteria)),
        ])
    }

    /// Authenticated record and evaluator identities for the PostgreSQL owner's
    /// in-transaction checks against live registry revisions and signing material.
    pub fn promotion_evidence(&self) -> Option<Value> {
        let protected = self.protected.as_ref()?;
        let record = protected.record;
        let evaluations = record
            .evaluations()
            .iter()
            .map(|item| {
                json::obj([
                    ("criterion", json::s(&item.criterion_id)),
                    (
                        "signoff",
                        item.signoff_id.as_deref().map_or(Value::Null, json::s),
                    ),
                    ("evaluator", json::s(&item.evaluator_id)),
                    ("revision", Value::Int(item.registry_revision)),
                    ("version", json::s(&item.evaluator_version)),
                    ("implementation", json::s(&item.implementation_digest)),
                    ("environment", json::s(&item.environment_digest)),
                    (
                        "attestation",
                        item.attestation_id.as_deref().map_or(Value::Null, json::s),
                    ),
                ])
            })
            .collect();
        let attestations = protected
            .attestations
            .iter()
            .map(|item| {
                Some(json::obj([
                    ("id", json::s(item.attestation_id())),
                    ("key", json::s(item.key_id())),
                    ("material", json::s(item.key_digest().as_str())),
                    ("sha", json::s(json::digest(item.as_value()).ok()?.as_str())),
                ]))
            })
            .collect::<Option<Vec<_>>>()?;
        let mut evidence = json::obj([
            ("record_key", json::s(record.key_id())),
            ("record_material", json::s(record.key_digest().as_str())),
            ("record_sha", json::s(&record.record().record_digest)),
            ("issuer", json::s(record.issuer())),
            ("evaluations", Value::Arr(evaluations)),
            ("attestations", Value::Arr(attestations)),
        ]);
        if let Some((attempt, ids)) = self.quorum_attempt() {
            let (record_sha, digests) = self.quorum_manifest()?;
            let mut members = Vec::with_capacity(ids.len());
            for id in ids {
                let member = protected
                    .attestations
                    .iter()
                    .find(|a| a.attestation_id() == id)?;
                let doc = member.as_value();
                members.push(json::obj([
                    ("id", json::s(id)),
                    ("sha", json::s(digests.get(id)?.as_str())),
                    ("criterion", doc.get("criterion_id")?.clone()),
                    ("evaluator", doc.get("evaluator_id")?.clone()),
                    ("revision", doc.get("registry_revision")?.clone()),
                    ("verdict", doc.get("verdict")?.clone()),
                    ("key", json::s(member.key_id())),
                    ("material", json::s(member.key_digest().as_str())),
                ]));
            }
            let Value::Obj(fields) = &mut evidence else {
                return None;
            };
            fields.insert(
                "quorum".into(),
                json::obj([
                    ("attempt", json::s(attempt)),
                    ("envelope_sha", json::s(record_sha.as_str())),
                    ("members", Value::Arr(members)),
                ]),
            );
        }
        Some(evidence)
    }

    /// Finalized quorum attempt and exact evidence identities, in envelope order.
    pub fn quorum_attempt(&self) -> Option<(&str, Vec<&str>)> {
        let record = self.protected.as_ref()?.record;
        Some((record.attempt_id()?, record.contribution_ids()))
    }

    /// Exact authenticated bytes selected by the pinned source for durable audit.
    pub fn quorum_manifest(&self) -> Option<(&Digest, &BTreeMap<String, Digest>)> {
        let protected = self.protected.as_ref()?;
        Some((
            protected.record.envelope_digest()?,
            protected.member_digests?,
        ))
    }

    /// Revalidate the signing material, signed selection and evidence lifetimes
    /// at the final use point under the transaction's durable revocation fence.
    pub fn final_quorum_check(
        &self,
        view: &PromotionView,
        expected: &PromotionWrite,
        floor: Timestamp,
    ) -> Result<Timestamp, Refusal> {
        let protected = self
            .protected
            .as_ref()
            .ok_or(Refusal::AcceptancePolicyUnavailable)?;
        let record = protected.record;
        let key = protected
            .record_keys
            .record_key(record.key_id())
            .map_err(|_| acceptance(AcceptanceCode::KeyUnavailable))?;
        if !matches!(key, KeyStatus::Active(key) if &MaterialDigest::of(key.bytes()) == record.key_digest())
        {
            return Err(acceptance(AcceptanceCode::RecordUnauthenticated));
        }
        for member in protected.attestations {
            self.check_evaluator_key(member.key_id(), member.key_digest())?;
        }
        let now = self.final_transition_time(floor)?;
        if &self.check_at(view, now)? != expected {
            return Err(Refusal::PolicyDependencyMismatch);
        }
        Ok(now)
    }

    /// Read trusted time under the transaction fence for the sealed transition.
    pub fn final_transition_time(&self, floor: Timestamp) -> Result<Timestamp, Refusal> {
        let now = self.clock.read().map_err(|err| err.refusal())?.effective;
        if now < self.now || now < floor || self.deadline.is_some_and(|d| now >= d) {
            return Err(Refusal::TimeUnavailable);
        }
        Ok(now)
    }

    /// Every contribution from this evaluator must use its published key.
    pub fn check_contribution_key(
        &self,
        evaluator: &str,
        key: &str,
        digest: &MaterialDigest,
    ) -> Result<(), Refusal> {
        if let Some(p) = &self.protected {
            for (_, id) in p
                .record
                .contribution_bindings()
                .filter(|(e, _)| *e == evaluator)
            {
                if !p.attestations.iter().any(|a| {
                    a.attestation_id() == id && a.key_id() == key && a.key_digest() == digest
                }) {
                    return Err(acceptance(AcceptanceCode::AttestationUnauthenticated));
                }
            }
        }
        Ok(())
    }

    /// Validate the current signed selection against all stored requirements.
    pub fn check_signed_policy(&self, policy: Option<&StoredPolicy>) -> Result<(), Refusal> {
        let Some(protected) = &self.protected else {
            return Ok(());
        };
        let policy = policy.ok_or(Refusal::AcceptancePolicyUnavailable)?;
        let value = json::parse(policy.requirements.as_bytes())
            .map_err(|_| Refusal::AcceptancePolicyUnavailable)?;
        let stored = AcceptanceRequirements::from_value(&value)
            .map_err(|_| Refusal::AcceptancePolicyUnavailable)?;
        let guard = protected
            .policy_guard
            .ok_or(Refusal::AcceptancePolicyUnavailable)?;
        let current = guard.current(&self.key.tenant_id, &self.key.project_id, self.now)?;
        if current.acceptance != stored {
            return Err(Refusal::PolicyDependencyMismatch);
        }
        Ok(())
    }

    /// The attestation ids the record requires.
    pub fn attestation_ids(&self) -> Vec<&str> {
        self.protected
            .as_ref()
            .map_or_else(Vec::new, |p| p.record.attestation_ids())
    }

    /// The signoff ids the record names (references only, R8).
    pub fn signoff_ids(&self) -> Vec<&str> {
        self.protected
            .as_ref()
            .map_or_else(Vec::new, |p| p.record.signoff_ids())
    }

    /// The keys that authenticated the protected inputs, as `(key id,
    /// material digest, refusal)`: the record's key first, then each
    /// attestation's (J-3). The ledger looks every one up in `key_revocations`
    /// inside the promotion transaction (no cache) and refuses with the given
    /// code when the id or material was revoked, so a revocation recorded over
    /// `admin.sock` stops promotion at once even though the in-memory key
    /// source still holds the key.
    pub fn signing_keys(&self) -> Vec<(&str, &MaterialDigest, Refusal)> {
        let Some(p) = &self.protected else {
            return Vec::new();
        };
        let mut keys = vec![(
            p.record.key_id(),
            p.record.key_digest(),
            acceptance(AcceptanceCode::RecordUnauthenticated),
        )];
        for a in p.attestations {
            keys.push((
                a.key_id(),
                a.key_digest(),
                acceptance(AcceptanceCode::AttestationUnauthenticated),
            ));
        }
        keys
    }

    /// Check that the runner-purpose key pinned at publication is still current, and
    /// that any attestation naming it was verified with the same material. The key
    /// source must be independent of the ledger transaction.
    pub fn check_evaluator_key(
        &self,
        key_id: &str,
        expected: &MaterialDigest,
    ) -> Result<(), Refusal> {
        use AcceptanceCode::{AttestationKeyUnavailable, AttestationUnauthenticated};
        let protected = self
            .protected
            .as_ref()
            .ok_or(acceptance(AttestationUnauthenticated))?;
        let key = protected
            .runner_keys
            .runner_key(key_id)
            .map_err(|_| acceptance(AttestationKeyUnavailable))?;
        if !matches!(key, KeyStatus::Active(key) if &MaterialDigest::of(key.bytes()) == expected)
            || protected.attestations.iter().any(|attestation| {
                attestation.key_id() == key_id && attestation.key_digest() != expected
            })
        {
            return Err(acceptance(AttestationUnauthenticated));
        }
        Ok(())
    }

    /// The promotion's requester and agent (excluded signers, O-7).
    pub fn parties(&self) -> &[SubjectId] {
        &self.parties
    }

    /// Trusted time of the held use-time decision.
    pub fn observed_at(&self) -> Timestamp {
        self.now
    }

    /// The checks on the stored state (module documentation), in order:
    /// workflow, compare-and-set, then for a protected transition the policy
    /// and its dependency, then [`crate::acceptance::check_use`]. Returns what to write.
    pub fn check(&self, view: &PromotionView) -> Result<PromotionWrite, Refusal> {
        self.check_at(view, self.now)
    }

    fn check_at(&self, view: &PromotionView, now: Timestamp) -> Result<PromotionWrite, Refusal> {
        let workflow = view.workflow.as_ref().ok_or(Refusal::WorkflowUnknown)?;
        if self.expected_revision != Some(workflow.revision) || workflow.state != self.from_state {
            return Err(Refusal::RevisionConflict(ConflictStage::Transaction));
        }
        let revision = workflow
            .revision
            .checked_add(1)
            .ok_or(Refusal::RevisionConflict(ConflictStage::StoredRevision))?;
        let receipt_id = format!("promotion:{}:{revision}", self.key.workflow_id);
        let Some(protected) = &self.protected else {
            return Ok(PromotionWrite {
                revision,
                receipt_id,
                last_promotion: None,
                record_id: None,
                attestation_ids: Vec::new(),
                signoff_ids: Vec::new(),
            });
        };
        let policy = view
            .policy
            .as_ref()
            .ok_or(Refusal::AcceptancePolicyUnavailable)?;
        let requirements = json::parse(policy.requirements.as_bytes())
            .ok()
            .and_then(|v| AcceptanceRequirements::from_value(&v).ok())
            .ok_or(Refusal::AcceptancePolicyUnavailable)?;
        let empty = BTreeMap::new();
        let quorums = if let Some(guard) = protected.policy_guard {
            let current = guard.current(&self.key.tenant_id, &self.key.project_id, now)?;
            if current.acceptance != requirements {
                return Err(Refusal::PolicyDependencyMismatch);
            }
            &current.quorums
        } else {
            &empty
        };
        if self.protection_policy_sha.as_deref()
            != Some(requirements.policy.acceptance_policy_bundle_sha.as_str())
        {
            return Err(Refusal::PolicyDependencyMismatch);
        }
        let record = protected.record.record();
        let current = CurrentState {
            tenant_id: self.key.tenant_id.clone(),
            project_id: self.key.project_id.clone(),
            task_id: workflow.task_id.clone(),
            workflow_id: self.key.workflow_id.clone(),
            transition: writ_kernel::contracts::Transition {
                from_state: self.from_state.clone(),
                to_state: self.to_state.clone(),
            },
            artifact_snapshot_id: workflow.artifact_snapshot_id.clone(),
            artifact_digest: workflow.artifact_digest.clone(),
            policy: requirements.policy.clone(),
            state_revision: StateRevision::new(workflow.revision)
                .ok_or(Refusal::RevisionConflict(ConflictStage::StoredRevision))?,
            now,
            consumed_record_ids: if view.record_consumed {
                vec![record.acceptance_record_id.clone()]
            } else {
                Vec::new()
            },
            revoked_evaluator_ids: view
                .registry
                .iter()
                .filter(|(_, e)| e.revoked)
                .map(|(id, _)| id.clone())
                .collect(),
        };
        let mut entries = Vec::with_capacity(view.registry.len());
        for (id, stored) in &view.registry {
            let entry = json::parse(stored.entry.as_bytes())
                .ok()
                .and_then(|v| RegistryEntry::validate(&v).ok())
                .ok_or(Refusal::Acceptance(AcceptanceCode::RegistryUnavailable))?;
            entries.push((id.clone(), entry));
        }
        let registry = |id: &str| {
            entries
                .iter()
                .find(|(e, _)| e == id)
                .map(|(_, entry)| entry.clone())
        };
        let consumption = check_use_with_quorum(
            protected.record,
            &UseContext {
                current: &current,
                requirements: &requirements,
                registry: &registry,
                attestations: protected.attestations,
                consumed_attestations: &view.consumed_attestations,
                signoffs: &view.signoffs,
                promotion_parties: &self.parties,
            },
            quorums,
        )
        .map_err(|code| match code {
            AcceptanceCode::Signoff(c) => Refusal::Approval(c),
            other => Refusal::Acceptance(other),
        })?;
        Ok(PromotionWrite {
            revision,
            last_promotion: Some(LastPromotion {
                receipt_id: receipt_id.clone(),
                record_id: record.acceptance_record_id.clone(),
                artifact_snapshot_id: record.artifact_snapshot_id.clone(),
                artifact_digest: record.artifact_digest.clone(),
                acceptance_policy_bundle_sha: requirements
                    .policy
                    .acceptance_policy_bundle_sha
                    .clone(),
                authorization_bundle_sha: self.authorization_bundle_sha.to_string(),
            }),
            receipt_id,
            record_id: Some(record.acceptance_record_id.clone()),
            attestation_ids: consumption.attestation_ids,
            signoff_ids: consumption.signoff_ids,
        })
    }
}

/// A stored promotion context of one signoff (X7; module documentation).
/// Built only by [`Broker::request_signoff`].
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SignoffRequest {
    signoff_id: String,
    tenant_id: String,
    project_id: String,
    workflow_id: String,
    acceptance_record_id: String,
    criterion_id: String,
    from_state: String,
    to_state: String,
    state_revision: i64,
    requester: SubjectId,
    agent: Option<SubjectId>,
    request_fingerprint: String,
    created_at: Timestamp,
    deadline_at: Timestamp,
    seal_key: Option<(String, MaterialDigest)>,
    record_key: (String, MaterialDigest),
}

impl SignoffRequest {
    /// Exact signing keys used for source authentication. Legacy unkeyed ingress has no seal key.
    pub fn source_keys(&self) -> (Option<&(String, MaterialDigest)>, &(String, MaterialDigest)) {
        (self.seal_key.as_ref(), &self.record_key)
    }

    /// The signoff id (from the verified record).
    pub fn signoff_id(&self) -> &str {
        &self.signoff_id
    }
    /// Tenant.
    pub fn tenant_id(&self) -> &str {
        &self.tenant_id
    }
    /// Project.
    pub fn project_id(&self) -> &str {
        &self.project_id
    }
    /// Workflow.
    pub fn workflow_id(&self) -> &str {
        &self.workflow_id
    }
    /// The record naming the signoff.
    pub fn acceptance_record_id(&self) -> &str {
        &self.acceptance_record_id
    }
    /// The human criterion.
    pub fn criterion_id(&self) -> &str {
        &self.criterion_id
    }
    /// Transition source state.
    pub fn from_state(&self) -> &str {
        &self.from_state
    }
    /// Transition destination state.
    pub fn to_state(&self) -> &str {
        &self.to_state
    }
    /// The record's state revision.
    pub fn state_revision(&self) -> i64 {
        self.state_revision
    }
    /// The sealed request's principal under its verifying adapter.
    pub fn requester(&self) -> &SubjectId {
        &self.requester
    }
    /// The sealed request's agent under the same adapter, if any.
    pub fn agent(&self) -> Option<&SubjectId> {
        self.agent.as_ref()
    }
    /// The sealed request's D-012 fingerprint.
    pub fn request_fingerprint(&self) -> &str {
        &self.request_fingerprint
    }
    /// Trusted time it was requested.
    pub fn created_at(&self) -> Timestamp {
        self.created_at
    }
    /// The trusted deadline of this promotion context (D-043 Y1): the
    /// earliest of the verified record's `expires_at`, the human criterion's
    /// `fresh_until` in that record and the sealed request's `deadline_at`.
    /// A signoff for it never outlives this.
    pub fn deadline_at(&self) -> Timestamp {
        self.deadline_at
    }
}

/// What the promotion transaction committed or replayed.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum PromotionOutcome {
    /// Committed now.
    Committed {
        /// The new revision.
        revision: i64,
        /// The promotion receipt id.
        receipt_id: String,
    },
    /// An identical earlier promotion: its durable receipt.
    Replayed {
        /// Its revision.
        revision: i64,
        /// Its receipt id.
        receipt_id: String,
    },
}

/// The answer of [`Broker::promote`].
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Promotion {
    /// The outcome or the (audited) refusal.
    pub result: Result<PromotionOutcome, Refusal>,
    /// The failed promotion transaction, if it failed (its stage and whether
    /// an issued commit has an unknown outcome).
    pub failure: Option<TxFailure>,
}

/// Authenticated, scope-bound facts for one unsuccessful promotion response.
pub struct TransitionRefusal {
    code: String,
    metadata: Value,
    seal_key: Option<(String, MaterialDigest)>,
    record_key: Option<(String, MaterialDigest)>,
}

impl TransitionRefusal {
    /// The broker refusal delivered to the caller.
    pub fn code(&self) -> &str {
        &self.code
    }
    /// Keyed ingress identity for the ledger's J-3 revocation fence.
    pub fn seal_key(&self) -> Option<&(String, MaterialDigest)> {
        self.seal_key.as_ref()
    }

    /// Authenticated record key; the ledger rechecks revocation before attributing its ID.
    pub fn record_key(&self) -> Option<&(String, MaterialDigest)> {
        self.record_key.as_ref()
    }

    /// CC-A08 metadata for this audit row. A presented grant is never evidence of approval.
    pub fn metadata(&self, record_current: bool) -> Value {
        let mut metadata = self.metadata.clone();
        if !record_current {
            if let Value::Obj(fields) = &mut metadata {
                fields.insert("record_id".into(), Value::Null);
            }
        }
        metadata
    }
}

struct TransitionAttempt {
    key: WorkflowKey,
    revision: i64,
    fingerprint: String,
    request_id: Option<String>,
    from_state: Option<String>,
    to_state: Option<String>,
    decision: Option<(&'static str, String)>,
    record_id: Option<String>,
    grant_presented: bool,
    seal_key: Option<(String, MaterialDigest)>,
    record_key: Option<(String, MaterialDigest)>,
}

impl TransitionAttempt {
    fn new(
        key: &WorkflowKey,
        revision: i64,
        verified: &VerifiedRequest,
        grant_presented: bool,
    ) -> Self {
        let raw = verified.request();
        let attributes = raw.get("action").and_then(|a| a.get("attributes"));
        let state = |name| {
            attributes
                .and_then(|a| a.get(name))
                .and_then(Value::as_str)
                .filter(|s| writ_kernel::ids::is_name(s))
                .map(str::to_owned)
        };
        Self {
            key: key.clone(),
            revision,
            fingerprint: verified.fingerprint().as_str().to_owned(),
            request_id: raw
                .get("request_id")
                .and_then(Value::as_str)
                .filter(|s| !s.is_empty() && s.chars().count() <= 128)
                .map(str::to_owned),
            from_state: state("from_state"),
            to_state: state("to_state"),
            decision: None,
            record_id: None,
            record_key: None,
            seal_key: verified
                .seal_key()
                .map(|(id, digest)| (id.as_str().into(), digest.clone())),
            grant_presented,
        }
    }

    fn refused(self, refusal: &Refusal, unknown: bool) -> TransitionRefusal {
        let (status, reason) = self.decision.unzip();
        TransitionRefusal {
            code: refusal.code().to_owned(),
            seal_key: self.seal_key,
            record_key: self.record_key,
            metadata: json::obj([
                ("tenant_id", Value::Str(self.key.tenant_id)),
                ("project_id", Value::Str(self.key.project_id)),
                ("workflow_id", Value::Str(self.key.workflow_id)),
                ("revision", Value::Int(self.revision)),
                (
                    "request_id",
                    self.request_id.map_or(Value::Null, Value::Str),
                ),
                ("request_fingerprint", Value::Str(self.fingerprint)),
                (
                    "from_state",
                    self.from_state.map_or(Value::Null, Value::Str),
                ),
                ("to_state", self.to_state.map_or(Value::Null, Value::Str)),
                ("decision_status", status.map_or(Value::Null, json::s)),
                ("decision_reason", reason.map_or(Value::Null, Value::Str)),
                ("record_id", self.record_id.map_or(Value::Null, Value::Str)),
                ("grant_presented", Value::Bool(self.grant_presented)),
                (
                    "outcome",
                    json::s(if unknown { "unknown" } else { "refused" }),
                ),
            ]),
        }
    }
}

#[derive(Default)]
struct PromotionAudit {
    failure: Option<TxFailure>,
    attempt: Option<TransitionAttempt>,
}

/// An operator or service as presented on an administrative channel.
#[derive(Clone, Copy, Debug)]
pub struct AdminPresentation<'a> {
    /// Channel.
    pub channel: &'a str,
    /// Claimed operator or service id.
    pub operator: &'a str,
    /// Authority-specific proof.
    pub credential: &'a [u8],
}

/// Administrative operations.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum AdminOperation {
    /// Create a workflow.
    CreateWorkflow,
    /// Update a workflow's artifact.
    UpdateArtifact,
    /// Activate a project's acceptance policy.
    ActivateAcceptancePolicy,
    /// Register an evaluator.
    RegisterEvaluator,
    /// Revoke an evaluator.
    RevokeEvaluator,
}

impl AdminOperation {
    /// Stored operation name.
    pub fn as_str(self) -> &'static str {
        match self {
            AdminOperation::CreateWorkflow => "create_workflow",
            AdminOperation::UpdateArtifact => "update_artifact",
            AdminOperation::ActivateAcceptancePolicy => "activate_acceptance_policy",
            AdminOperation::RegisterEvaluator => "register_evaluator",
            AdminOperation::RevokeEvaluator => "revoke_evaluator",
        }
    }
}

/// The authenticated, authorized operator and its provenance.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct AuthorizedOperator {
    /// Operator or service id.
    pub id: String,
    /// Issuer or realm.
    pub issuer: String,
    /// Channel it was authenticated on.
    pub channel: String,
    /// The authority's authentication-evidence reference (never a credential).
    pub evidence_ref: String,
}

/// Why an administrative request was refused (operator diagnostics).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum AdminRefusal {
    /// Not authenticated.
    Unauthenticated,
    /// Authenticated, not authorized for this operation, tenant or project.
    Unauthorized,
}

/// Authenticates and authorizes operators for administrative operations
/// (D-036 item 5). No production implementation.
pub trait WorkflowAuthority {
    /// The operator `presentation` authenticates, if authorized for
    /// `operation` on the tenant and project.
    fn authorize(
        &self,
        presentation: &AdminPresentation<'_>,
        operation: AdminOperation,
        tenant_id: &str,
        project_id: &str,
    ) -> Result<AuthorizedOperator, AdminRefusal>;
}

/// An administrative request.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum AdminRequest {
    /// Create `key` in `initial_state` at revision 0 with the artifact.
    CreateWorkflow {
        /// Workflow.
        key: WorkflowKey,
        /// Task.
        task_id: String,
        /// Initial state (never protected).
        initial_state: String,
        /// Snapshot id.
        artifact_snapshot_id: String,
        /// Digest.
        artifact_digest: String,
    },
    /// Replace the artifact (revision + 1).
    UpdateArtifact {
        /// Workflow.
        key: WorkflowKey,
        /// New snapshot id.
        artifact_snapshot_id: String,
        /// New digest.
        artifact_digest: String,
    },
    /// Activate the project's acceptance policy.
    ActivateAcceptancePolicy {
        /// Tenant.
        tenant_id: String,
        /// Project.
        project_id: String,
        /// The requirement set (kernel `AcceptanceRequirements` contract).
        requirements: Value,
        /// Effect kind to required workflow states.
        effect_prerequisites: Vec<(String, Vec<String>)>,
    },
    /// Register (or re-register at a higher revision) an evaluator.
    RegisterEvaluator {
        /// The entry (validated `evaluator-registry-entry/1`, status active).
        entry: Value,
    },
    /// Revoke an evaluator of the tenant and project.
    RevokeEvaluator {
        /// Tenant.
        tenant_id: String,
        /// Project.
        project_id: String,
        /// Evaluator.
        evaluator_id: String,
    },
}

/// A validated administrative change: built only by the broker.
pub struct AdminChange<'a> {
    request: AdminRequest,
    authorization_bundle_sha: Option<String>,
    operator: AuthorizedOperator,
    at: Timestamp,
    requirements_text: Option<String>,
    registry_revision: Option<i64>,
    publisher: Option<EvaluatorPublication<'a>>,
}

impl AdminChange<'_> {
    /// Loaded authorization bundle held while checking workflow initialization.
    pub fn authorization_bundle_sha(&self) -> Option<&str> {
        self.authorization_bundle_sha.as_deref()
    }

    /// Exact human authorization for D-052 evaluator registry operations.
    pub fn publisher(&self) -> Option<&EvaluatorPublication<'_>> {
        self.publisher.as_ref()
    }

    /// The request.
    pub fn request(&self) -> &AdminRequest {
        &self.request
    }

    /// The operator and provenance.
    pub fn operator(&self) -> &AuthorizedOperator {
        &self.operator
    }

    /// Trusted time of the change.
    pub fn at(&self) -> Timestamp {
        self.at
    }

    /// Canonical text of an activated requirement set.
    pub fn requirements_text(&self) -> Option<&str> {
        self.requirements_text.as_deref()
    }

    /// The registry revision of a registered entry.
    pub fn registry_revision(&self) -> Option<i64> {
        self.registry_revision
    }
}

fn authorize_operator(
    authority: &dyn WorkflowAuthority,
    presentation: &AdminPresentation<'_>,
    operation: AdminOperation,
    tenant: &str,
    project: &str,
) -> Result<AuthorizedOperator, Refusal> {
    let operator = authority
        .authorize(presentation, operation, tenant, project)
        .map_err(|r| match r {
            AdminRefusal::Unauthenticated => Refusal::OperatorUnauthenticated,
            AdminRefusal::Unauthorized => Refusal::OperatorUnauthorized,
        })?;
    let ok = |s: &str| !s.is_empty() && s.chars().count() <= 256;
    if operator.id != presentation.operator
        || operator.channel != presentation.channel
        || ![
            &operator.id,
            &operator.issuer,
            &operator.channel,
            &operator.evidence_ref,
        ]
        .iter()
        .all(|f| ok(f))
    {
        return Err(Refusal::OperatorUnauthenticated);
    }
    Ok(operator)
}

fn validate_acceptance_policy(
    requirements: &Value,
    effect_prerequisites: &[(String, Vec<String>)],
) -> Result<String, Refusal> {
    AcceptanceRequirements::from_value(requirements).map_err(|_| Refusal::AdminRequestInvalid)?;
    let states_ok = effect_prerequisites.iter().all(|(kind, states)| {
        writ_kernel::ids::is_kind(kind)
            && !states.is_empty()
            && states.iter().all(|s| writ_kernel::ids::is_name(s))
    });
    if !states_ok {
        return Err(Refusal::AdminRequestInvalid);
    }
    json::canonical(requirements).map_err(|_| Refusal::AdminRequestInvalid)
}

/// A store with a durable, scope-ordered acceptance policy for multiple workers.
pub trait VersionedAcceptancePolicyLedger: crate::store::GrantLedger {
    /// Publish the validated change if the current revision matches. Exact
    /// replay of the successor returns that revision without another write.
    fn publish_acceptance_policy(
        &self,
        expected: i64,
        change: &AdminChange<'_>,
    ) -> Result<Result<i64, Refusal>, TxFailure>;
}

impl<L: VersionedAcceptancePolicyLedger + ?Sized> crate::grants::GrantService<'_, L>
where
    for<'a> &'a L: LedgerStore,
{
    /// Activate the project's requirements through the same authenticated
    /// operator and validation as workflow administration, with a durable CAS.
    pub fn activate_acceptance_policy(
        &self,
        authority: &dyn WorkflowAuthority,
        presentation: &AdminPresentation<'_>,
        expected: i64,
        request: AdminRequest,
    ) -> Result<i64, Refusal> {
        let result = (|| {
            let AdminRequest::ActivateAcceptancePolicy {
                tenant_id,
                project_id,
                requirements,
                effect_prerequisites,
            } = &request
            else {
                return Err(Refusal::AdminRequestInvalid);
            };
            let operator = authorize_operator(
                authority,
                presentation,
                AdminOperation::ActivateAcceptancePolicy,
                tenant_id,
                project_id,
            )?;
            if expected < 0
                || expected == i64::MAX
                || !writ_kernel::ids::is_id(tenant_id)
                || !writ_kernel::ids::is_id(project_id)
            {
                return Err(Refusal::AdminRequestInvalid);
            }
            let _hold = self.active.exclusive();
            let at = self.observe()?.at();
            let requirements_text = Some(validate_acceptance_policy(
                requirements,
                effect_prerequisites,
            )?);
            let change = AdminChange {
                authorization_bundle_sha: None,
                request,
                operator,
                at,
                requirements_text,
                registry_revision: None,
                publisher: None,
            };
            self.ledger
                .publish_acceptance_policy(expected, &change)
                .map_err(|failure| Refusal::LedgerUnavailable(failure.error))?
        })();
        self.audited(result)
    }
}

/// Workflow transaction owner that can authenticate the presenter and every
/// governed source contributing to a human signoff.
pub trait DelegatedWorkflowLedger: WorkflowLedger + crate::execute::DelegatedGrantLedger {
    /// Read an existing receipt under the presenter's current issuer fence.
    fn delegated_promotion_receipt(
        &self,
        _presenter: &Self::Proof<'_>,
        verified: &VerifiedRequest,
        tenant: &str,
        key: &str,
    ) -> Result<Result<Option<(String, PromotionOutcome)>, Refusal>, StoreError> {
        self.verified_promotion_receipt(verified, tenant, key)
    }

    /// The full set of current signoff source proofs supplied by trusted integration.
    type Sources<'a>: ?Sized;
    /// Store signed source fingerprints authenticated inside the owner transaction.
    fn record_delegated_sources(
        &self,
        requests: &[SignoffRequest],
        proof: &Self::Proof<'_>,
        observed: ObservedTime,
    ) -> Result<Result<(), Refusal>, TxFailure>;
    /// Verify all relevant sources and consume the signoffs atomically with promotion.
    fn promote_with_sources(
        &self,
        intent: &PromotionIntent<'_>,
        presenter: Option<&Self::Proof<'_>>,
        sources: &Self::Sources<'_>,
    ) -> Result<Result<PromotionOutcome, Refusal>, TxFailure>;
}

/// The workflow operations of a ledger (M3-05).
pub trait WorkflowLedger: Sync {
    /// Whether this store has the disposable quorum audit and consumption fence.
    fn allows_quorum(&self) -> bool {
        false
    }

    /// The stored workflow (read; `None`: unknown).
    fn workflow(&self, key: &WorkflowKey) -> Result<Option<StoredWorkflow>, StoreError>;

    /// The promotion receipt of (tenant, idempotency key) as (fingerprint,
    /// outcome) (read; `None`: none).
    fn promotion_receipt(
        &self,
        tenant_id: &str,
        idempotency_key: &str,
    ) -> Result<Option<(String, PromotionOutcome)>, StoreError>;

    /// Read replay under the verified ingress identity. A multi-worker ledger
    /// can fence the current seal and receipt together even on a terminal retry.
    fn verified_promotion_receipt(
        &self,
        _verified: &VerifiedRequest,
        tenant: &str,
        key: &str,
    ) -> Result<Result<Option<(String, PromotionOutcome)>, Refusal>, StoreError> {
        self.promotion_receipt(tenant, key).map(Ok)
    }

    /// One fenced administrative transaction plus its `admin_events` row.
    /// Store-level refusals: `WORKFLOW_EXISTS`, `WORKFLOW_UNKNOWN`,
    /// `REGISTRY_REVISION_STALE`, `EVALUATOR_UNREGISTERED`.
    fn administer(&self, change: &AdminChange) -> Result<Result<(), Refusal>, TxFailure>;

    /// Commit a D-052 change with its audit, ceremony and monotonic revision. Recheck
    /// the pinned publisher and trust immediately before commit, with no ledger reentry.
    fn publish_evaluator(
        &self,
        change: &AdminChange<'_>,
    ) -> Result<Result<(), Refusal>, TxFailure> {
        let _ = change;
        Err(TxFailure::new(
            TxStage::Begin,
            StoreError::Unavailable {
                category: "transaction evaluator_publication".into(),
                code: "unsupported".into(),
            },
        ))
    }

    /// The fenced `promote` transaction (module documentation).
    fn promote(
        &self,
        intent: &PromotionIntent<'_>,
    ) -> Result<Result<PromotionOutcome, Refusal>, TxFailure>;

    /// The `signoff_request` transaction: store each context (one row per
    /// signoff id and request fingerprint; an existing row is kept). The
    /// provided implementation (a ledger without signoff storage) stores
    /// nothing and fails with the code `unsupported`.
    fn record_signoff_requests(&self, requests: &[SignoffRequest]) -> Result<(), TxFailure> {
        let _ = requests;
        Err(TxFailure::new(
            TxStage::Begin,
            StoreError::Unavailable {
                category: "transaction signoff_request".into(),
                code: "unsupported".into(),
            },
        ))
    }
}

/// The promotion's requester (the sealed principal under its verifying
/// adapter) and agent (under the same adapter), as approval requests name
/// them ([`crate::approval_store::approval_request_for`]).
fn promotion_parties(authorized: &Authorized<'_>) -> Vec<SubjectId> {
    let request = authorized.request();
    let realm = &request.principal.verified_by;
    let mut parties = vec![SubjectId::new(realm, &request.principal.id)];
    if let Some(agent) = request.agent_id.as_deref() {
        parties.push(SubjectId::new(realm, agent));
    }
    parties
}

/// D-038 item 2: the use-time kernel decision's stale expected revision is
/// the same condition as the transaction's compare-and-set and is answered
/// `REVISION_CONFLICT` at the broker boundary; every other refusal passes
/// unchanged (the kernel itself is not changed).
fn use_time_conflict(refusal: Refusal) -> Refusal {
    match &refusal {
        Refusal::Decision { reason, .. } if reason.as_str() == "STATE_REVISION_CONFLICT" => {
            Refusal::RevisionConflict(ConflictStage::UseTimeDecision)
        }
        _ => refusal,
    }
}

fn acceptance(code: AcceptanceCode) -> Refusal {
    Refusal::Acceptance(code)
}

impl<'a, L, A> Broker<'a, L, A>
where
    L: ExecuteLedger + WorkflowLedger + ?Sized,
    for<'b> &'b L: LedgerStore,
    A: EffectAdapter + ?Sized,
{
    /// Verify that management receipts use the same ledger as waiver mutations.
    pub fn uses_waiver_ledger(&self, ledger: &L) -> bool {
        std::ptr::eq(self.grants().ledger, ledger)
    }

    /// Prepare and persist the exact waiver context for human review.
    pub fn request_waiver(
        &self,
        invocation: &WaiverInvocation<'_>,
    ) -> Result<Result<WaiverBinding, Refusal>, TxFailure>
    where
        L: WaiverLedger,
    {
        self.request_waiver_guarded(invocation, None)
    }

    /// Request a waiver and recheck configured management access in the ledger transaction.
    pub fn request_waiver_guarded(
        &self,
        invocation: &WaiverInvocation<'_>,
        management: Option<&WaiverManagement<'_>>,
    ) -> Result<Result<WaiverBinding, Refusal>, TxFailure>
    where
        L: WaiverLedger,
    {
        self.with_waiver_intent(invocation, management, |ledger, intent| {
            ledger.request_waiver(intent)
        })
    }

    /// Begin a fresh human ceremony for the previously displayed waiver context.
    pub fn begin_waiver(
        &self,
        invocation: &WaiverInvocation<'_>,
        waiver_id: &str,
        subject: &SubjectId,
        idempotency_key: &str,
    ) -> Result<Result<WaiverChallenge, Refusal>, TxFailure>
    where
        L: WaiverLedger,
    {
        self.begin_waiver_guarded(invocation, waiver_id, subject, idempotency_key, None)
    }

    /// Begin the human ceremony with a management access check at the ledger transaction.
    pub fn begin_waiver_guarded(
        &self,
        invocation: &WaiverInvocation<'_>,
        waiver_id: &str,
        subject: &SubjectId,
        idempotency_key: &str,
        management: Option<&WaiverManagement<'_>>,
    ) -> Result<Result<WaiverChallenge, Refusal>, TxFailure>
    where
        L: WaiverLedger,
    {
        let op = CeremonyOp::Waive {
            waiver_id: waiver_id.to_string(),
        };
        self.with_waiver_intent(invocation, management, |ledger, intent| {
            ledger.begin_waiver(
                &CeremonyBegin {
                    op: &op,
                    subject,
                    idempotency_key,
                    now: intent.now(),
                },
                intent,
            )
        })
    }

    /// Verify the human assertion and record the waiver in one ledger transaction.
    pub fn finish_waiver(
        &self,
        invocation: &WaiverInvocation<'_>,
        waiver_id: &str,
        challenge_id: &str,
        response: &[u8],
        idempotency_key: &str,
    ) -> Result<Result<CeremonyOutcome, Refusal>, TxFailure>
    where
        L: WaiverLedger,
    {
        self.finish_waiver_guarded(
            invocation,
            waiver_id,
            challenge_id,
            response,
            idempotency_key,
            None,
        )
    }

    /// Record a human waiver with a management access check at the ledger transaction.
    pub fn finish_waiver_guarded(
        &self,
        invocation: &WaiverInvocation<'_>,
        waiver_id: &str,
        challenge_id: &str,
        response: &[u8],
        idempotency_key: &str,
        management: Option<&WaiverManagement<'_>>,
    ) -> Result<Result<CeremonyOutcome, Refusal>, TxFailure>
    where
        L: WaiverLedger,
    {
        let op = CeremonyOp::Waive {
            waiver_id: waiver_id.to_string(),
        };
        self.with_waiver_intent(invocation, management, |ledger, intent| {
            ledger.finish_waiver(
                &CeremonyFinish {
                    op: &op,
                    challenge_id,
                    response,
                    idempotency_key,
                    now: intent.now(),
                },
                intent,
            )
        })
    }

    /// Resolve a recorded waiver in current context. The result carries a waived criterion.
    pub fn validate_waiver(
        &self,
        invocation: &WaiverInvocation<'_>,
        waiver_id: &str,
    ) -> Result<Result<WaiverBinding, Refusal>, TxFailure>
    where
        L: WaiverLedger,
    {
        self.with_waiver_intent(invocation, None, |ledger, intent| {
            ledger.validate_waiver(waiver_id, intent)
        })
    }

    fn with_waiver_intent<T>(
        &self,
        invocation: &WaiverInvocation<'_>,
        management: Option<&WaiverManagement<'_>>,
        operation: impl FnOnce(&L, &WaiverIntent<'_>) -> Result<Result<T, Refusal>, TxFailure>,
    ) -> Result<Result<T, Refusal>, TxFailure>
    where
        L: WaiverLedger,
    {
        let ledger = self.grants().ledger;
        if invocation.disposable_fixture && !ledger.allows_disposable_waiver_fixture_ingress() {
            return Ok(self.grants().audited(Err(Refusal::IngressUnauthenticated)));
        }
        let Some((policy, snapshots)) = self.waiver_context() else {
            return Ok(self
                .grants()
                .audited(Err(Refusal::AcceptancePolicyUnavailable)));
        };
        let shared = self.grants().active.shared();
        let key = &invocation.request.workflow;
        let _workflow = self
            .workflow_locks
            .lock(&key.tenant_id, &workflow_lock_name(key));
        let prepared = (|| {
            let requested = invocation.request;
            let sealed = ActionRequest::from_value(invocation.verified.request())
                .map_err(|_| Refusal::RequestScopeMismatch)?;
            let resource = sealed
                .action
                .resource
                .canonical_resource_id
                .as_deref()
                .ok_or(Refusal::RequestScopeMismatch)?;
            if sealed.tenant_id != key.tenant_id
                || sealed.project_id != key.project_id
                || sealed.action.kind != TRANSITION_KIND
                || sealed.parent_session_id.is_some()
                || workflow_id(resource, &key.tenant_id, &key.project_id).as_deref()
                    != Some(key.workflow_id.as_str())
                || sealed.expected_state_revision.map(StateRevision::get)
                    != Some(requested.expected_revision)
            {
                return Err(Refusal::RequestScopeMismatch);
            }
            let workflow = ledger
                .workflow(key)
                .map_err(Refusal::LedgerUnavailable)?
                .ok_or(Refusal::WorkflowUnknown)?;
            let revision = StateRevision::new(workflow.revision)
                .ok_or(Refusal::RevisionConflict(ConflictStage::StoredRevision))?;
            let now = self.grants().observe()?;
            let inputs = shared.trusted_inputs(revision);
            let authorized =
                authorize(invocation.verified, &inputs, &now).map_err(use_time_conflict)?;
            let protection = match shared.policy() {
                Policy::Loaded(bundle) => bundle.protection(),
                Policy::Absent | Policy::Rejected => None,
            }
            .ok_or(Refusal::AcceptancePolicyUnavailable)?;
            let transition = check_transition(authorized.request(), resource, Some(protection))
                .map_err(|code| Refusal::Kernel(code.as_str()))?;
            let artifact = transition.binding.ok_or(Refusal::RequestScopeMismatch)?;
            if transition.from_state != requested.from_state
                || transition.to_state != requested.to_state
                || transition.from_state != workflow.state
                || artifact.artifact_snapshot_id != workflow.artifact_snapshot_id
                || artifact.artifact_digest != workflow.artifact_digest
            {
                return Err(Refusal::RequestScopeMismatch);
            }
            match snapshots
                .check(
                    &key.tenant_id,
                    &key.project_id,
                    &workflow.artifact_snapshot_id,
                    &workflow.artifact_digest,
                )
                .map_err(|_| acceptance(AcceptanceCode::ArtifactIntegrityUnavailable))?
            {
                SnapshotCheck::Matches => {}
                SnapshotCheck::Differs | SnapshotCheck::Unknown => {
                    return Err(acceptance(AcceptanceCode::ArtifactIntegrityViolation));
                }
            }
            let realm = &sealed.principal.verified_by;
            let requester = SubjectId::new(realm, &sealed.principal.id);
            let agent = sealed.agent_id.as_ref().map(|id| SubjectId::new(realm, id));
            if !requester.is_well_formed() || agent.as_ref().is_some_and(|p| !p.is_well_formed()) {
                return Err(Refusal::RequestScopeMismatch);
            }
            Ok(WaiverIntent {
                governed: !ledger.allows_disposable_waiver_fixture_ingress(),
                ingress_keys: self.waiver_ingress_keys(),
                verified: invocation.verified,
                request: requested,
                policy,
                requester,
                agent,
                now,
                deadline: sealed.deadline_at,
                workflow,
                authorization_digest: authorized.policy_bundle_sha().to_string(),
                acceptance_digest: protection.acceptance_policy_bundle_sha.clone(),
                management,
                clock: self.grants().clock,
            })
        })();
        match prepared {
            Ok(intent) => operation(ledger, &intent),
            Err(refusal) => Ok(self.grants().audited(Err(refusal))),
        }
    }

    /// Promote a workflow (module documentation). Refusals are audited.
    pub fn promote(
        &self,
        trust: &Trust<'_>,
        verified: &VerifiedRequest,
        grant: Option<&GrantLabel>,
    ) -> Promotion {
        let mut audit = PromotionAudit::default();
        let result = self.promote_held(
            trust,
            verified,
            grant,
            &mut audit,
            |v, t, k| self.grants().ledger.verified_promotion_receipt(v, t, k),
            |intent| self.grants().ledger.promote(intent),
        );
        self.finish_promotion(result, audit)
    }

    /// Promote using an issuer-attested presenter. The normal promotion
    /// transaction still controls acceptance, grant and signoff consumption.
    pub fn promote_delegated(
        &self,
        trust: &Trust<'_>,
        presenter: &L::Proof<'_>,
        sources: &L::Sources<'_>,
        grant: Option<&GrantLabel>,
    ) -> Promotion
    where
        L: DelegatedWorkflowLedger,
    {
        let mut audit = PromotionAudit::default();
        let result = self
            .delegated_workflow_request(presenter)
            .and_then(|request| {
                self.promote_held(
                    trust,
                    &request,
                    grant,
                    &mut audit,
                    |v, t, k| {
                        self.grants()
                            .ledger
                            .delegated_promotion_receipt(presenter, v, t, k)
                    },
                    |intent| {
                        self.grants()
                            .ledger
                            .promote_with_sources(intent, Some(presenter), sources)
                    },
                )
            });
        self.finish_promotion(result, audit)
    }

    /// A separately authenticated presenter using a signoff with governed contributors.
    pub fn promote_with_signoff_lineages(
        &self,
        trust: &Trust<'_>,
        request: &VerifiedRequest,
        sources: &L::Sources<'_>,
        grant: Option<&GrantLabel>,
    ) -> Promotion
    where
        L: DelegatedWorkflowLedger,
    {
        let mut audit = PromotionAudit::default();
        let result = self.promote_held(
            trust,
            request,
            grant,
            &mut audit,
            |v, t, k| self.grants().ledger.verified_promotion_receipt(v, t, k),
            |intent| {
                self.grants()
                    .ledger
                    .promote_with_sources(intent, None, sources)
            },
        );
        self.finish_promotion(result, audit)
    }

    fn finish_promotion(
        &self,
        result: Result<PromotionOutcome, Refusal>,
        audit: PromotionAudit,
    ) -> Promotion {
        if let Err(refusal) = &result {
            let mut ledger = self.grants().ledger;
            if let Some(attempt) = audit
                .attempt
                .filter(|_| !matches!(refusal, Refusal::IngressUnauthenticated))
            {
                let unknown = audit.failure.as_ref().is_some_and(|f| f.outcome_unknown);
                let _ = ledger.record_transition_refusal(&attempt.refused(refusal, unknown));
            } else {
                let _ = ledger.record_refusal(refusal.code());
            }
        }
        Promotion {
            result,
            failure: audit.failure,
        }
    }

    fn delegated_workflow_request(&self, proof: &L::Proof<'_>) -> Result<VerifiedRequest, Refusal>
    where
        L: DelegatedWorkflowLedger,
    {
        let observed = self.grants().observe()?;
        self.grants()
            .ledger
            .authenticate_delegated(proof, observed)
            .map_err(|f| Refusal::LedgerUnavailable(f.error))??
            .delegated_projection()
            .ok_or(Refusal::IngressUnauthenticated)
    }

    fn promote_held(
        &self,
        trust: &Trust<'_>,
        verified: &VerifiedRequest,
        grant: Option<&GrantLabel>,
        audit: &mut PromotionAudit,
        receipt: impl FnOnce(
            &VerifiedRequest,
            &str,
            &str,
        )
            -> Result<Result<Option<(String, PromotionOutcome)>, Refusal>, StoreError>,
        commit: impl FnOnce(
            &PromotionIntent<'_>,
        ) -> Result<Result<PromotionOutcome, Refusal>, TxFailure>,
    ) -> Result<PromotionOutcome, Refusal> {
        let shared = self.grants().active.shared();
        let observed = self.grants().observe()?;
        let request = verified.request();
        let tenant = request
            .get("tenant_id")
            .and_then(Value::as_str)
            .unwrap_or("");
        let project = request
            .get("project_id")
            .and_then(Value::as_str)
            .unwrap_or("");
        let kind = request
            .get("action")
            .and_then(|a| a.get("kind"))
            .and_then(Value::as_str);
        let resource = request
            .get("action")
            .and_then(|a| a.get("resource"))
            .and_then(|r| r.get("canonical_resource_id"))
            .and_then(Value::as_str)
            .unwrap_or("");
        if kind != Some(TRANSITION_KIND) {
            return Err(Refusal::RequestScopeMismatch);
        }
        let scoped_key = || {
            Some(WorkflowKey {
                tenant_id: tenant.to_owned(),
                project_id: project.to_owned(),
                workflow_id: workflow_id(resource, tenant, project)?,
            })
        };
        // An existing receipt for the key is answered first (M1 promote step 1): an
        // identical sealed request replays its durable receipt whatever the workflow's
        // current revision, so a retry after an unknown commit outcome recovers from
        // durable state; any other request with the key is a conflict.
        let idempotency_key = request
            .get("idempotency_key")
            .and_then(Value::as_str)
            .unwrap_or("");
        if let Some((fingerprint, outcome)) =
            receipt(verified, tenant, idempotency_key).map_err(Refusal::LedgerUnavailable)??
        {
            return if fingerprint == verified.fingerprint().as_str() {
                Ok(outcome)
            } else {
                // Do not let an audit-only scope lookup alter receipt replay semantics.
                if let Some((key, stored)) = scoped_key().and_then(|key| {
                    self.grants()
                        .ledger
                        .workflow(&key)
                        .ok()
                        .flatten()
                        .map(|row| (key, row))
                }) {
                    audit.attempt = Some(TransitionAttempt::new(
                        &key,
                        stored.revision,
                        verified,
                        grant.is_some(),
                    ));
                }
                Err(Refusal::IdempotencyConflict)
            };
        }
        let key = scoped_key().ok_or(Refusal::RequestScopeMismatch)?;
        let ledger = self.grants().ledger;
        let stored = ledger
            .workflow(&key)
            .map_err(Refusal::LedgerUnavailable)?
            .ok_or(Refusal::WorkflowUnknown)?;
        let revision = StateRevision::new(stored.revision)
            .ok_or(Refusal::RevisionConflict(ConflictStage::StoredRevision))?;
        let attempt = audit.attempt.insert(TransitionAttempt::new(
            &key,
            stored.revision,
            verified,
            grant.is_some(),
        ));
        let inputs = shared.trusted_inputs(revision);
        let authorized = authorize(verified, &inputs, &observed).map_err(|refusal| {
            if let Refusal::Decision { status, reason } = &refusal {
                attempt.decision = Some((status.as_str(), reason.as_str().to_owned()));
            }
            use_time_conflict(refusal)
        })?;
        let decision = authorized.decision();
        attempt.decision = Some((
            decision.status.as_str(),
            decision.reason_code.as_str().to_owned(),
        ));
        let protection = match authorized.hold().policy() {
            Policy::Loaded(bundle) => bundle.protection().cloned(),
            Policy::Absent | Policy::Rejected => None,
        };
        let transition = check_transition(authorized.request(), resource, protection.as_ref())
            .map_err(|code| Refusal::Kernel(code.as_str()))?;
        let reserve = match ReserveRequest::new(&authorized, observed, grant) {
            Err(Refusal::ApprovalRequired) => {
                // A delegated projection needs its own lineage-aware pending writer.
                if verified.seal_key().is_some()
                    && json::digest(verified.request())
                        .is_ok_and(|digest| digest.as_str() == verified.fingerprint().as_str())
                {
                    if let Some(approval) =
                        crate::approval_store::approval_request_for(&authorized, observed)
                    {
                        let _ = ledger.record_approval_request(&approval);
                    }
                }
                return Err(Refusal::ApprovalRequired);
            }
            other => other?,
        };
        let (record, attestations) = match &transition.binding {
            None => (None, Vec::new()),
            Some(binding) => {
                let (record, attestations) = self.protected_inputs(trust, &key, &authorized)?;
                let r = record.record();
                if (
                    &binding.acceptance_record_id,
                    &binding.artifact_snapshot_id,
                    &binding.artifact_digest,
                ) != (
                    &r.acceptance_record_id,
                    &r.artifact_snapshot_id,
                    &r.artifact_digest,
                ) {
                    return Err(acceptance(AcceptanceCode::BindingMismatch));
                }
                if r.tenant_id == key.tenant_id
                    && r.project_id == key.project_id
                    && r.workflow_id == key.workflow_id
                    && r.task_id == stored.task_id
                    && r.state_revision == revision
                    && r.artifact_snapshot_id == stored.artifact_snapshot_id
                    && r.artifact_digest == stored.artifact_digest
                    && r.transition.from_state == transition.from_state
                    && r.transition.to_state == transition.to_state
                {
                    attempt.record_id = Some(r.acceptance_record_id.clone());
                    attempt.record_key =
                        Some((record.key_id().into(), record.key_digest().clone()));
                }
                (Some(record), attestations)
            }
        };
        let (_attempt_guard, member_digests) =
            if let Some(record) = record.as_ref().filter(|r| r.attempt_id().is_some()) {
                let scope = AttemptScope {
                    workflow: &key,
                    task_id: &stored.task_id,
                    revision: stored.revision,
                    artifact_snapshot_id: &stored.artifact_snapshot_id,
                    artifact_digest: &stored.artifact_digest,
                    from_state: &transition.from_state,
                    to_state: &transition.to_state,
                    policy_sha: &protection
                        .as_ref()
                        .ok_or(Refusal::AcceptancePolicyUnavailable)?
                        .acceptance_policy_bundle_sha,
                };
                let attempt = trust
                    .records
                    .current_attempt(&scope)
                    .map_err(|_| acceptance(AcceptanceCode::SourceUnavailable))?
                    .ok_or(acceptance(AcceptanceCode::RecordUnknown))?;
                let members = record.contribution_ids();
                let selected = attempt.members();
                if Some(attempt.attempt_id()) != record.attempt_id()
                    || attempt.record_id() != record.record().acceptance_record_id
                    || Some(attempt.record_digest()) != record.envelope_digest()
                    || selected.len() != members.len()
                {
                    return Err(acceptance(AcceptanceCode::BindingMismatch));
                }
                for id in members {
                    let member = attestations
                        .iter()
                        .find(|a| a.attestation_id() == id)
                        .ok_or(acceptance(AcceptanceCode::AttestationBindingMismatch))?;
                    let digest = json::digest(member.as_value())
                        .map_err(|_| acceptance(AcceptanceCode::AttestationMalformed))?;
                    if selected.get(id) != Some(&digest) {
                        return Err(acceptance(AcceptanceCode::AttestationBindingMismatch));
                    }
                }
                let member_digests = selected.clone();
                (Some(attempt), Some(member_digests))
            } else {
                (None, None)
            };
        // Both the record and every authenticated runner contribution may name evidence.
        let mut digests: BTreeSet<&str> = record
            .iter()
            .flat_map(|r| r.evaluations())
            .flat_map(|evaluation| evaluation.evidence_digests.iter().map(String::as_str))
            .collect();
        for attestation in &attestations {
            let entries = attestation
                .as_value()
                .get("evidence_digests")
                .and_then(Value::as_arr)
                .ok_or(acceptance(AcceptanceCode::AttestationMalformed))?;
            for entry in entries {
                digests.insert(
                    entry
                        .as_str()
                        .ok_or(acceptance(AcceptanceCode::AttestationMalformed))?,
                );
            }
        }
        let _evidence_fence = if digests.is_empty() {
            None
        } else {
            let unavailable = || acceptance(AcceptanceCode::EvidenceUnavailable);
            let catalog = self.evidence_catalog.ok_or_else(unavailable)?;
            Some(
                catalog
                    .resolve(tenant, project, &digests.into_iter().collect::<Vec<_>>())
                    .map_err(|_| unavailable())?,
            )
        };
        let intent = PromotionIntent {
            request: &reserve,
            key: key.clone(),
            from_state: transition.from_state.clone(),
            to_state: transition.to_state.clone(),
            expected_revision: authorized
                .request()
                .expected_state_revision
                .map(StateRevision::get),
            clock: self.grants().clock,
            deadline: authorized.request().deadline_at,
            protected: record.as_ref().map(|record| ProtectedInputs {
                record,
                attestations: &attestations,
                runner_keys: trust.runner_keys,
                policy_guard: self.quorum_policy,
                record_keys: trust.record_keys,
                member_digests: member_digests.as_ref(),
            }),
            authorization_bundle_sha: authorized.policy_bundle_sha(),
            protection_policy_sha: protection.map(|p| p.acceptance_policy_bundle_sha),
            now: observed.at(),
            parties: promotion_parties(&authorized),
        };
        let _workflow = self
            .workflow_locks
            .lock(&key.tenant_id, &workflow_lock_name(&key));
        let _key = self
            .grants()
            .key_locks
            .lock(reserve.tenant_id(), reserve.idempotency_key());
        match commit(&intent) {
            Ok(answer) => answer,
            Err(f) => {
                let refusal = Refusal::LedgerUnavailable(f.error.clone());
                audit.failure = Some(f);
                Err(refusal)
            }
        }
    }

    /// Store the promotion contexts of the signoffs a `/2` record names
    /// (X7; module documentation). Returns the signoff ids. Refusals:
    /// `TIME_UNAVAILABLE`; `REQUEST_SCOPE_MISMATCH` (not a transition, or a
    /// resource outside the request's scope); `WORKFLOW_UNKNOWN`; the record
    /// (`ACCEPTANCE_RECORD_UNKNOWN`, `ACCEPTANCE_SOURCE_UNAVAILABLE`, its
    /// verification codes, `PERMIT_BINDING_MISMATCH` when the request's
    /// acceptance attributes or workflow differ from the record);
    /// `ACCEPTANCE_HUMAN_UNAVAILABLE` when the record names no signoff (a
    /// `/1` record or no human criterion); `LEDGER_UNAVAILABLE`. Audited.
    pub fn request_signoff(
        &self,
        trust: &Trust<'_>,
        verified: &VerifiedRequest,
    ) -> Result<Vec<String>, Refusal> {
        let result = self.request_signoff_held(trust, verified, |rows, _| {
            self.grants().ledger.record_signoff_requests(rows).map(Ok)
        });
        self.grants().audited(result)
    }

    /// Record human-signoff contexts of an authenticated delegated transition
    /// against its verified acceptance record and the current issuer journal.
    pub fn request_delegated_signoff(
        &self,
        trust: &Trust<'_>,
        proof: &L::Proof<'_>,
    ) -> Result<Vec<String>, Refusal>
    where
        L: DelegatedWorkflowLedger,
    {
        let result = self.delegated_workflow_request(proof).and_then(|request| {
            self.request_signoff_held(trust, &request, |rows, now| {
                self.grants()
                    .ledger
                    .record_delegated_sources(rows, proof, now)
            })
        });
        self.grants().audited(result)
    }

    fn request_signoff_held(
        &self,
        trust: &Trust<'_>,
        verified: &VerifiedRequest,
        persist: impl FnOnce(&[SignoffRequest], ObservedTime) -> Result<Result<(), Refusal>, TxFailure>,
    ) -> Result<Vec<String>, Refusal> {
        use AcceptanceCode::*;
        let _shared = self.grants().active.shared();
        let observed: ObservedTime = self.grants().observe()?;
        let request = verified.request();
        let field = |k: &str| request.get(k).and_then(Value::as_str).unwrap_or("");
        let (tenant, project) = (field("tenant_id"), field("project_id"));
        let action = request.get("action");
        if action.and_then(|a| a.get("kind")).and_then(Value::as_str) != Some(TRANSITION_KIND) {
            return Err(Refusal::RequestScopeMismatch);
        }
        let resource = action
            .and_then(|a| a.get("resource"))
            .and_then(|r| r.get("canonical_resource_id"))
            .and_then(Value::as_str)
            .unwrap_or("");
        let key = WorkflowKey {
            tenant_id: tenant.to_string(),
            project_id: project.to_string(),
            workflow_id: workflow_id(resource, tenant, project)
                .ok_or(Refusal::RequestScopeMismatch)?,
        };
        let ledger = self.grants().ledger;
        ledger
            .workflow(&key)
            .map_err(Refusal::LedgerUnavailable)?
            .ok_or(Refusal::WorkflowUnknown)?;
        let attrs = action.and_then(|a| a.get("attributes"));
        let attr = |k: &str| attrs.and_then(|a| a.get(k)).and_then(Value::as_str);
        let record_id = attr("acceptance_record_id").ok_or(acceptance(RecordUnknown))?;
        let doc = trust
            .records
            .record(tenant, project, record_id)
            .map_err(|_| acceptance(SourceUnavailable))?
            .ok_or(acceptance(RecordUnknown))?;
        if doc.get("contract_version").and_then(Value::as_str)
            == Some(crate::acceptance::RECORD_CONTRACT_V3)
            && !self.grants().ledger.allows_quorum()
        {
            return Err(Refusal::AcceptancePolicyUnavailable);
        }
        let record = verify_record(&doc, trust.record_keys).map_err(acceptance)?;
        let r = record.record();
        let same = r.acceptance_record_id == record_id
            && r.tenant_id == key.tenant_id
            && r.project_id == key.project_id
            && r.workflow_id == key.workflow_id
            && attr("artifact_snapshot_id") == Some(r.artifact_snapshot_id.as_str())
            && attr("artifact_digest") == Some(r.artifact_digest.as_str())
            && attr("from_state") == Some(r.transition.from_state.as_str())
            && attr("to_state") == Some(r.transition.to_state.as_str());
        if !same {
            return Err(acceptance(BindingMismatch));
        }
        // The sealed principal and agent under the verifying adapter (as
        // `promotion_parties` and approval requests name them).
        let principal = request.get("principal");
        let realm = principal
            .and_then(|p| p.get("verified_by"))
            .and_then(Value::as_str)
            .unwrap_or("");
        let requester = SubjectId::new(
            realm,
            principal
                .and_then(|p| p.get("id"))
                .and_then(Value::as_str)
                .unwrap_or(""),
        );
        let agent = request
            .get("agent_id")
            .and_then(Value::as_str)
            .map(|a| SubjectId::new(realm, a));
        if !requester.is_well_formed() || agent.as_ref().is_some_and(|a| !a.is_well_formed()) {
            return Err(Refusal::RequestScopeMismatch);
        }
        let sealed = (requester, agent);
        // D-043 Y1: the trusted deadline of this promotion context (the sealed request's
        // deadline only shortens; a malformed one refuses).
        let request_deadline = match request.get("deadline_at") {
            None | Some(Value::Null) => None,
            Some(v) => Some(
                v.as_str()
                    .and_then(Timestamp::parse_strict)
                    .ok_or(Refusal::RequestScopeMismatch)?,
            ),
        };
        let deadline = |criterion: &str| {
            let fresh = r
                .criteria
                .iter()
                .find(|c| c.criterion_id == criterion)
                .map(|c| c.fresh_until);
            [Some(r.expires_at), fresh, request_deadline]
                .into_iter()
                .flatten()
                .min()
                .unwrap_or(r.expires_at)
        };
        let named: Vec<(&str, &str)> = record
            .evaluations()
            .iter()
            .filter_map(|e| Some((e.criterion_id.as_str(), e.signoff_id.as_deref()?)))
            .collect();
        if record.version() == RecordVersion::V1 || named.is_empty() {
            return Err(acceptance(HumanUnavailable));
        }
        let requests: Vec<SignoffRequest> = named
            .iter()
            .map(|(criterion, id)| SignoffRequest {
                signoff_id: id.to_string(),
                tenant_id: key.tenant_id.clone(),
                project_id: key.project_id.clone(),
                workflow_id: key.workflow_id.clone(),
                acceptance_record_id: r.acceptance_record_id.clone(),
                criterion_id: criterion.to_string(),
                from_state: r.transition.from_state.clone(),
                to_state: r.transition.to_state.clone(),
                state_revision: r.state_revision.get(),
                requester: sealed.0.clone(),
                agent: sealed.1.clone(),
                request_fingerprint: verified.fingerprint().as_str().to_string(),
                created_at: observed.at(),
                deadline_at: deadline(criterion),
                seal_key: verified
                    .seal_key()
                    .map(|(id, material)| (id.as_str().to_owned(), material.clone())),
                record_key: (record.key_id().to_owned(), record.key_digest().clone()),
            })
            .collect();
        persist(&requests, observed).map_err(|f| Refusal::LedgerUnavailable(f.error))??;
        Ok(named.into_iter().map(|(_, id)| id.to_string()).collect())
    }

    /// Read and verify the record a protected transition names, its
    /// attestations and its snapshot (immutable, authenticated inputs).
    fn protected_inputs(
        &self,
        trust: &Trust<'_>,
        key: &WorkflowKey,
        authorized: &Authorized<'_>,
    ) -> Result<(VerifiedRecord, Vec<VerifiedAttestation>), Refusal> {
        use AcceptanceCode::*;
        let attrs = authorized.request().action.attributes.as_ref();
        let record_id = attrs
            .and_then(|a| a.get("acceptance_record_id"))
            .and_then(Value::as_str)
            .ok_or(acceptance(RecordUnknown))?;
        let doc = trust
            .records
            .record(&key.tenant_id, &key.project_id, record_id)
            .map_err(|_| acceptance(SourceUnavailable))?
            .ok_or(acceptance(RecordUnknown))?;
        let record = verify_record(&doc, trust.record_keys).map_err(acceptance)?;
        if record.record().acceptance_record_id != record_id {
            return Err(acceptance(BindingMismatch));
        }
        let now = authorized.decision().decided_at;
        let mut attestations = Vec::new();
        let contributions = record
            .contribution_ids()
            .into_iter()
            .collect::<BTreeSet<_>>();
        for id in record.attestation_ids() {
            let doc = trust
                .attestations
                .attestation(&key.tenant_id, &key.project_id, id)
                .map_err(|_| acceptance(AttestationSourceUnavailable))?
                .ok_or(acceptance(AttestationUnknown))?;
            if record.version() == RecordVersion::V3 {
                let version = if contributions.contains(id) {
                    "runner-attestation/2"
                } else {
                    "runner-attestation/1"
                };
                if doc.get("contract_version").and_then(Value::as_str) != Some(version)
                    || !crate::acceptance::bounded_quorum_attestation(&doc)
                {
                    return Err(acceptance(AttestationMalformed));
                }
            }
            attestations
                .push(verify_attestation(&doc, trust.runner_keys, now).map_err(acceptance)?);
        }
        let r = record.record();
        match trust
            .snapshots
            .check(
                &key.tenant_id,
                &key.project_id,
                &r.artifact_snapshot_id,
                &r.artifact_digest,
            )
            .map_err(|_| acceptance(ArtifactIntegrityUnavailable))?
        {
            SnapshotCheck::Matches => {}
            SnapshotCheck::Differs | SnapshotCheck::Unknown => {
                return Err(acceptance(ArtifactIntegrityViolation));
            }
        }
        Ok((record, attestations))
    }

    /// Publish or revoke in a disposable evaluator scope under exact fresh human authority.
    /// The policy fence orders this operation with protected promotion. A transaction failure
    /// can have an unknown outcome, which the caller must recover from durable audit.
    pub fn publish_evaluator(
        &self,
        authority: &impl EvaluatorPublisher,
        presentation: &AdminPresentation<'_>,
        dependencies: &EvaluatorDependencies<'_>,
        intent: &EvaluatorIntent,
    ) -> Result<Result<(), Refusal>, TxFailure> {
        let result =
            self.publish_evaluator_held(authority, presentation, dependencies, intent, None);
        result.map(|result| self.grants().audited(result))
    }

    /// Verify that management receipt reads use the same ledger as evaluator mutations.
    pub fn uses_evaluator_ledger(&self, ledger: &L) -> bool {
        std::ptr::eq(self.grants().ledger, ledger)
    }

    /// Same evaluator mutation, with an additionally bound management attempt and commit check.
    pub fn publish_evaluator_managed(
        &self,
        authority: &impl EvaluatorPublisher,
        presentation: &AdminPresentation<'_>,
        dependencies: &EvaluatorDependencies<'_>,
        intent: &EvaluatorIntent,
        management: &crate::evaluator_publication::ManagedEvaluatorAuthorization<'_>,
    ) -> Result<Result<(), Refusal>, TxFailure> {
        let result = self.publish_evaluator_held(
            authority,
            presentation,
            dependencies,
            intent,
            Some(management),
        );
        result.map(|result| self.grants().audited(result))
    }

    fn publish_evaluator_held(
        &self,
        authority: &impl EvaluatorPublisher,
        presentation: &AdminPresentation<'_>,
        dependencies: &EvaluatorDependencies<'_>,
        intent: &EvaluatorIntent,
        management: Option<&crate::evaluator_publication::ManagedEvaluatorAuthorization<'_>>,
    ) -> Result<Result<(), Refusal>, TxFailure> {
        let _hold = self.grants().active.exclusive();
        let prepared = (|| {
            let current = authority.current().map_err(|refusal| match refusal {
                AdminRefusal::Unauthenticated => Refusal::OperatorUnauthenticated,
                AdminRefusal::Unauthorized => Refusal::OperatorUnauthorized,
            })?;
            Ok((current, self.grants().observe()?.at()))
        })();
        let (current, now) = match prepared {
            Ok(prepared) => prepared,
            Err(refusal) => return Ok(Err(refusal)),
        };
        let publisher = match EvaluatorPublication::authorize(
            intent,
            presentation,
            &current,
            dependencies,
            self.grants().clock,
            now,
        ) {
            Ok(publisher) => publisher.with_management(management),
            Err(refusal) => return Ok(Err(refusal)),
        };
        let request = intent.request().clone();
        let change = AdminChange {
            authorization_bundle_sha: None,
            registry_revision: Some(publisher.expected_revision() + 1),
            request,
            operator: publisher.operator().clone(),
            at: now,
            requirements_text: None,
            publisher: Some(publisher),
        };
        self.grants().ledger.publish_evaluator(&change)
    }

    /// Perform an administrative operation (module documentation): authorize,
    /// validate, then one fenced transaction under the exclusive gate.
    /// Refusals are audited.
    pub fn administer(
        &self,
        authority: &dyn WorkflowAuthority,
        presentation: &AdminPresentation<'_>,
        snapshots: &dyn SnapshotStore,
        request: AdminRequest,
    ) -> Result<(), Refusal> {
        let result = self.administer_held(authority, presentation, snapshots, request);
        self.grants().audited(result)
    }

    fn administer_held(
        &self,
        authority: &dyn WorkflowAuthority,
        presentation: &AdminPresentation<'_>,
        snapshots: &dyn SnapshotStore,
        request: AdminRequest,
    ) -> Result<(), Refusal> {
        let (operation, tenant, project) =
            admin_scope(&request).ok_or(Refusal::AdminRequestInvalid)?;
        self.administer_held_scoped(
            authority,
            presentation,
            snapshots,
            operation,
            tenant,
            project,
            request,
        )
    }

    #[allow(clippy::too_many_arguments)]
    fn administer_held_scoped(
        &self,
        authority: &dyn WorkflowAuthority,
        presentation: &AdminPresentation<'_>,
        snapshots: &dyn SnapshotStore,
        operation: AdminOperation,
        tenant: String,
        project: String,
        request: AdminRequest,
    ) -> Result<(), Refusal> {
        let operator = authorize_operator(authority, presentation, operation, &tenant, &project)?;
        let hold = self.grants().active.exclusive();
        let observed = self.grants().observe()?;
        let mut requirements_text = None;
        let mut registry_revision = None;
        match &request {
            AdminRequest::CreateWorkflow {
                key,
                task_id,
                initial_state,
                artifact_snapshot_id,
                artifact_digest,
            } => {
                let valid = writ_kernel::ids::is_id(&key.tenant_id)
                    && writ_kernel::ids::is_id(&key.project_id)
                    && writ_kernel::ids::is_name(&key.workflow_id)
                    && writ_kernel::ids::is_id(task_id)
                    && writ_kernel::ids::is_name(initial_state)
                    && writ_kernel::ids::is_snapshot_id(artifact_snapshot_id)
                    && writ_kernel::ids::is_digest(artifact_digest);
                if !valid {
                    return Err(Refusal::AdminRequestInvalid);
                }
                // Never start in a protected state or the target of a protected edge.
                let protection = match hold.policy() {
                    Policy::Loaded(bundle) => bundle.protection().cloned(),
                    Policy::Absent | Policy::Rejected => None,
                };
                let protection = protection.ok_or(Refusal::Kernel("PROTECTION_UNAVAILABLE"))?;
                if protection
                    .protected_to_states
                    .iter()
                    .any(|s| s == initial_state)
                    || protection
                        .protected_transitions
                        .iter()
                        .any(|e| &e.to_state == initial_state)
                {
                    return Err(Refusal::WorkflowInitialStateProtected);
                }
                snapshot(snapshots, key, artifact_snapshot_id, artifact_digest)?;
            }
            AdminRequest::UpdateArtifact {
                key,
                artifact_snapshot_id,
                artifact_digest,
            } => {
                if !writ_kernel::ids::is_snapshot_id(artifact_snapshot_id)
                    || !writ_kernel::ids::is_digest(artifact_digest)
                {
                    return Err(Refusal::AdminRequestInvalid);
                }
                snapshot(snapshots, key, artifact_snapshot_id, artifact_digest)?;
            }
            AdminRequest::ActivateAcceptancePolicy {
                requirements,
                effect_prerequisites,
                ..
            } => {
                requirements_text = Some(validate_acceptance_policy(
                    requirements,
                    effect_prerequisites,
                )?);
            }
            AdminRequest::RegisterEvaluator { entry } => {
                RegistryEntry::validate(entry).map_err(|_| Refusal::AdminRequestInvalid)?;
                if entry.get("status").and_then(Value::as_str) != Some("active") {
                    return Err(Refusal::AdminRequestInvalid);
                }
                registry_revision = entry.get("registry_revision").and_then(Value::as_int);
            }
            AdminRequest::RevokeEvaluator { evaluator_id, .. } => {
                if !writ_kernel::ids::is_name(evaluator_id) {
                    return Err(Refusal::AdminRequestInvalid);
                }
            }
        }
        let change = AdminChange {
            authorization_bundle_sha: match hold.policy() {
                Policy::Loaded(bundle) => Some(bundle.sha.to_string()),
                Policy::Absent | Policy::Rejected => None,
            },
            request,
            operator,
            at: observed.at(),
            requirements_text,
            registry_revision,
            publisher: None,
        };
        let answer = self.grants().ledger.administer(&change);
        drop(hold);
        answer.map_err(|f| Refusal::LedgerUnavailable(f.error))?
    }
}

fn snapshot(
    snapshots: &dyn SnapshotStore,
    key: &WorkflowKey,
    id: &str,
    digest: &str,
) -> Result<(), Refusal> {
    match snapshots
        .check(&key.tenant_id, &key.project_id, id, digest)
        .map_err(|_| acceptance(AcceptanceCode::ArtifactIntegrityUnavailable))?
    {
        SnapshotCheck::Matches => Ok(()),
        SnapshotCheck::Differs | SnapshotCheck::Unknown => {
            Err(acceptance(AcceptanceCode::ArtifactIntegrityViolation))
        }
    }
}

/// The operation and the tenant and project an administrative request is
/// scoped to (an evaluator entry's own scope).
fn admin_scope(request: &AdminRequest) -> Option<(AdminOperation, String, String)> {
    let owned = |op, t: &str, p: &str| Some((op, t.to_string(), p.to_string()));
    match request {
        AdminRequest::CreateWorkflow { key, .. } => owned(
            AdminOperation::CreateWorkflow,
            &key.tenant_id,
            &key.project_id,
        ),
        AdminRequest::UpdateArtifact { key, .. } => owned(
            AdminOperation::UpdateArtifact,
            &key.tenant_id,
            &key.project_id,
        ),
        AdminRequest::ActivateAcceptancePolicy {
            tenant_id,
            project_id,
            ..
        } => owned(
            AdminOperation::ActivateAcceptancePolicy,
            tenant_id,
            project_id,
        ),
        AdminRequest::RevokeEvaluator {
            tenant_id,
            project_id,
            ..
        } => owned(AdminOperation::RevokeEvaluator, tenant_id, project_id),
        AdminRequest::RegisterEvaluator { entry } => {
            let scope = |k: &str| entry.get("scope")?.get(k)?.as_str();
            owned(
                AdminOperation::RegisterEvaluator,
                scope("tenant_id")?,
                scope("project_id")?,
            )
        }
    }
}

/// The workflow lock name of `key` within its tenant.
pub(crate) fn workflow_lock_name(key: &WorkflowKey) -> String {
    format!("{}/{}", key.project_id, key.workflow_id)
}
