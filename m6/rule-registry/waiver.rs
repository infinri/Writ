//! Synthetic M4-style waiver decisions. No broker or kernel authorization hook.

use std::collections::{BTreeMap, BTreeSet};
use writ_broker::human::SubjectId;
use writ_kernel::{
    contracts::{
        AcceptancePolicyRef, AcceptanceRequirements, CriterionClass, CriterionStatus, CurrentState,
        StateRevision, Transition,
    },
    ids::{is_digest, is_id, is_name, is_policy_version, is_snapshot_id},
    json::Digest,
    time::Timestamp,
};

pub const WAIVER_FIXTURE_CONTRACT: &str = "writ-waiver-approval-fixture/1";

/// Criterion classifications supplied by the fixture's policy author.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum WaiverRule {
    Permitted,
    Prohibited,
    InvariantDerived,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct WaiverTarget<'a> {
    pub policy: &'a AcceptancePolicyRef,
    pub tenant: &'a str,
    pub project: &'a str,
    pub task: &'a str,
    pub workflow: &'a str,
    pub transition: &'a Transition,
    pub state_revision: StateRevision,
    pub artifact_snapshot_id: &'a str,
    pub artifact_digest: &'a str,
    pub criterion: &'a str,
}

impl<'a> WaiverTarget<'a> {
    pub fn from_state(state: &'a CurrentState, criterion: &'a str) -> Self {
        Self {
            policy: &state.policy,
            tenant: &state.tenant_id,
            project: &state.project_id,
            task: &state.task_id,
            workflow: &state.workflow_id,
            transition: &state.transition,
            state_revision: state.state_revision,
            artifact_snapshot_id: &state.artifact_snapshot_id,
            artifact_digest: &state.artifact_digest,
            criterion,
        }
    }
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct WaiverRequest<'a> {
    pub id: &'a str,
    pub target: WaiverTarget<'a>,
    pub requester: SubjectId,
    pub reason: Digest,
    pub created_at: Timestamp,
    pub expires_at: Timestamp,
}

/// Test double for a checked M4 human decision. The subject comes from the
/// simulated authenticator and the role and revocation checks are explicit.
pub struct SyntheticDecision<'request, 'a> {
    pub request: &'request WaiverRequest<'a>,
    pub approver: SubjectId,
    pub approved: bool,
    pub authenticated: bool,
    pub active_scoped_approver: bool,
    pub decided_at: Timestamp,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum WaiverError {
    InvalidPolicy,
    InvalidRequest,
    PolicyMismatch,
    NonWaivable,
    BindingMismatch,
    ApprovalRefused,
    RequestDenied,
    Stale,
    RequestUsed,
}

#[derive(Debug, PartialEq, Eq)]
pub struct WaiverReceipt<'a> {
    pub request_id: &'a str,
    pub target: WaiverTarget<'a>,
    pub requester: SubjectId,
    pub approver: SubjectId,
    pub reason: Digest,
    pub decided_at: Timestamp,
    pub criterion_status: CriterionStatus,
}

pub struct WaiverFixture<'a> {
    requirements: &'a AcceptanceRequirements,
    rules: BTreeMap<&'a str, WaiverRule>,
    used_requests: BTreeSet<(&'a str, &'a str, &'a str)>,
}

impl<'a> WaiverFixture<'a> {
    pub fn new(
        requirements: &'a AcceptanceRequirements,
        rules: impl IntoIterator<Item = (&'a str, WaiverRule)>,
    ) -> Result<Self, WaiverError> {
        let policy = &requirements.policy;
        let mut criteria = BTreeSet::new();
        if !is_id(&policy.acceptance_policy_id)
            || !is_policy_version(&policy.acceptance_policy_version)
            || !is_digest(&policy.acceptance_policy_bundle_sha)
            || requirements.criteria.is_empty()
            || requirements.criteria.iter().any(|criterion| {
                !is_name(&criterion.criterion_id)
                    || criterion.required_class == CriterionClass::ModelAssisted
                    || !criteria.insert(criterion.criterion_id.as_str())
            })
        {
            return Err(WaiverError::InvalidPolicy);
        }
        let mut checked_rules = BTreeMap::new();
        for (criterion, rule) in rules {
            if !criteria.contains(criterion) || checked_rules.insert(criterion, rule).is_some() {
                return Err(WaiverError::InvalidPolicy);
            }
        }
        Ok(Self {
            requirements,
            rules: checked_rules,
            used_requests: BTreeSet::new(),
        })
    }

    /// Record a synthetic approval for the exact current criterion target.
    /// A receipt always carries Waived, which remains incomplete in the kernel.
    pub fn record(
        &mut self,
        request: &WaiverRequest<'a>,
        decision: &SyntheticDecision<'_, 'a>,
        current: &CurrentState,
    ) -> Result<WaiverReceipt<'a>, WaiverError> {
        let target = &request.target;
        if !is_id(request.id)
            || !is_id(target.tenant)
            || !is_id(target.project)
            || !is_id(target.task)
            || !is_name(target.workflow)
            || !is_name(&target.transition.from_state)
            || !is_name(&target.transition.to_state)
            || !is_snapshot_id(target.artifact_snapshot_id)
            || !is_digest(target.artifact_digest)
            || !request.requester.is_well_formed()
            || request.created_at >= request.expires_at
        {
            return Err(WaiverError::InvalidRequest);
        }
        if target.policy != &self.requirements.policy {
            return Err(WaiverError::PolicyMismatch);
        }
        if self.rules.get(target.criterion) != Some(&WaiverRule::Permitted) {
            return Err(WaiverError::NonWaivable);
        }
        if decision.request != request
            || WaiverTarget::from_state(current, target.criterion) != *target
        {
            return Err(WaiverError::BindingMismatch);
        }
        if !decision.authenticated
            || !decision.active_scoped_approver
            || !decision.approver.is_well_formed()
            || decision.approver == request.requester
        {
            return Err(WaiverError::ApprovalRefused);
        }
        let now = current.now;
        if now >= request.expires_at
            || decision.decided_at < request.created_at
            || decision.decided_at > now
        {
            return Err(WaiverError::Stale);
        }
        if !self
            .used_requests
            .insert((target.tenant, target.project, request.id))
        {
            return Err(WaiverError::RequestUsed);
        }
        if !decision.approved {
            return Err(WaiverError::RequestDenied);
        }
        Ok(WaiverReceipt {
            request_id: request.id,
            target: target.clone(),
            requester: request.requester.clone(),
            approver: decision.approver.clone(),
            reason: request.reason.clone(),
            decided_at: decision.decided_at,
            criterion_status: CriterionStatus::Waived,
        })
    }
}
