use super::PostgresLedger;
use crate::{driver_error, unavailable, write_transaction, Finish};
use writ_broker::policy::SharedPolicy;
use writ_broker::refusal::Refusal;
use writ_broker::store::{ExecutionStateLedger, StoreError, TxFailure, TxStage};
use writ_broker::workflow::{
    AdminChange, AdminRequest, LastPromotion, PromotionIntent, PromotionOutcome, StoredWorkflow,
    WorkflowKey, WorkflowLedger,
};

const CATEGORY: &str = "transaction workflow";

impl PostgresLedger {
    pub(super) fn record_signoff_rows(
        &self,
        tx: &mut postgres::Transaction<'_>,
        requests: &[writ_broker::workflow::SignoffRequest],
        governed: Option<&str>,
    ) -> Result<(), StoreError> {
        let epoch = Some(self.epoch);
        let [t, p, s, g, e] = self.binding.params(&epoch);
        for r in requests {
            if (r.tenant_id(), r.project_id()) != (self.binding.tenant(), self.binding.project())
                || r.agent().is_some_and(|a| a.issuer != r.requester().issuer)
            {
                return Err(unavailable(CATEGORY, "POSTGRES_SCOPE_UNAVAILABLE"));
            }
            let (seal, record) = r.source_keys();
            let (id, material) =
                seal.ok_or_else(|| unavailable(CATEGORY, "POSTGRES_SCOPE_UNAVAILABLE"))?;
            let sql = "SELECT writ_ledger.record_signoff_source(
                    $1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19,$20,$21,$22)";
            tx.query_one(
                sql,
                &[
                    t,
                    p,
                    s,
                    g,
                    e,
                    &r.signoff_id(),
                    &r.request_fingerprint(),
                    &r.workflow_id(),
                    &r.acceptance_record_id(),
                    &r.criterion_id(),
                    &r.from_state(),
                    &r.to_state(),
                    &r.state_revision(),
                    &r.requester().issuer,
                    &r.requester().subject,
                    &r.agent().map(|a| &a.subject),
                    &r.deadline_at().to_string(),
                    id,
                    &material.as_str(),
                    &record.0,
                    &record.1.as_str(),
                    &governed,
                ],
            )
            .map_err(|e| driver_error(CATEGORY, &e))?;
        }
        Ok(())
    }

    fn workflow_failure() -> TxFailure {
        TxFailure::new(
            TxStage::Body,
            unavailable(CATEGORY, "POSTGRES_WORKFLOW_AUTHORITY_UNAVAILABLE"),
        )
    }

    pub(super) fn read_workflow_locked(
        &self,
        tx: &mut postgres::Transaction<'_>,
        key: &WorkflowKey,
    ) -> Result<Option<StoredWorkflow>, StoreError> {
        if (key.tenant_id.as_str(), key.project_id.as_str())
            != (self.binding.tenant(), self.binding.project())
        {
            return Err(unavailable(CATEGORY, "POSTGRES_SCOPE_UNAVAILABLE"));
        }
        let epoch = Some(self.epoch);
        let [tenant, project, source, staged, epoch] = self.binding.params(&epoch);
        let decode = |error| driver_error(CATEGORY, &error);
        let row = tx
            .query_one(
                "SELECT * FROM writ_ledger.read_promoted_workflow($1,$2,$3,$4,$5,$6)",
                &[tenant, project, source, staged, epoch, &key.workflow_id],
            )
            .map_err(decode)?;
        self.verify_epoch(row.try_get("epoch").map_err(decode)?)?;
        let Some(revision) = row.try_get("revision").map_err(decode)? else {
            return Ok(None);
        };
        Ok(Some(StoredWorkflow {
            revision,
            task_id: row.try_get("task").map_err(decode)?,
            state: row.try_get("state").map_err(decode)?,
            artifact_snapshot_id: row.try_get("snapshot").map_err(decode)?,
            artifact_digest: row.try_get("digest").map_err(decode)?,
            last_promotion: match row
                .try_get::<_, Option<i64>>("promoted_revision")
                .map_err(decode)?
            {
                Some(revision) => Some(LastPromotion {
                    receipt_id: format!("promotion:{}:{revision}", key.workflow_id),
                    record_id: row.try_get("record_id").map_err(decode)?,
                    artifact_snapshot_id: row.try_get("promoted_snapshot").map_err(decode)?,
                    artifact_digest: row.try_get("promoted_digest").map_err(decode)?,
                    acceptance_policy_bundle_sha: row.try_get("acceptance_sha").map_err(decode)?,
                    authorization_bundle_sha: row.try_get("authorization_sha").map_err(decode)?,
                }),
                None => None,
            },
        }))
    }
}

impl ExecutionStateLedger for PostgresLedger {
    fn execution_revision(
        &self,
        key: &WorkflowKey,
        _policy: &SharedPolicy<'_>,
    ) -> Result<Option<i64>, StoreError> {
        Ok(self.workflow(key)?.map(|row| row.revision))
    }
}

impl WorkflowLedger for PostgresLedger {
    fn allows_quorum(&self) -> bool {
        true
    }

    fn workflow(&self, key: &WorkflowKey) -> Result<Option<StoredWorkflow>, StoreError> {
        let mut client = self.client.session(CATEGORY)?;
        write_transaction(&mut client, CATEGORY, |tx| {
            self.read_workflow_locked(tx, key).map(Finish::Rollback)
        })
        .map_err(StoreError::from)
    }

    fn record_signoff_requests(
        &self,
        requests: &[writ_broker::workflow::SignoffRequest],
    ) -> Result<(), TxFailure> {
        let mut client = self.client.begin_session(CATEGORY)?;
        write_transaction(&mut client, CATEGORY, |tx| {
            self.record_signoff_rows(tx, requests, None)?;
            Ok(Finish::Commit(()))
        })
    }

    fn administer(&self, change: &AdminChange<'_>) -> Result<Result<(), Refusal>, TxFailure> {
        let (key, task, state, snapshot, digest) = match change.request() {
            AdminRequest::CreateWorkflow {
                key,
                task_id,
                initial_state,
                artifact_snapshot_id,
                artifact_digest,
            } => (
                key,
                Some(task_id.as_str()),
                Some(initial_state.as_str()),
                artifact_snapshot_id,
                artifact_digest,
            ),
            AdminRequest::UpdateArtifact {
                key,
                artifact_snapshot_id,
                artifact_digest,
            } => (key, None, None, artifact_snapshot_id, artifact_digest),
            _ => return Err(Self::workflow_failure()),
        };
        if (key.tenant_id.as_str(), key.project_id.as_str())
            != (self.binding.tenant(), self.binding.project())
        {
            return Ok(Err(Refusal::RequestScopeMismatch));
        }
        let op = change.operator();
        let epoch = Some(self.epoch);
        let [tenant, project, source, staged, epoch] = self.binding.params(&epoch);
        let mut client = self.client.begin_session(CATEGORY)?;
        write_transaction(&mut client, CATEGORY, |tx| {
            let decode = |error| driver_error(CATEGORY, &error);
            let row=tx.query_one("SELECT * FROM writ_ledger.administer_workflow($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16)",
                &[tenant,project,source,staged,epoch,&key.workflow_id,&task,&state,snapshot,digest,&change.authorization_bundle_sha(),&op.id,&op.issuer,&op.channel,&op.evidence_ref,&change.at().to_string()]).map_err(decode)?;
            self.verify_epoch(row.try_get("epoch").map_err(decode)?)?;
            Ok(match row.try_get("outcome").map_err(decode)? {
                "committed" => Finish::Commit(Ok(())),
                "protected" => Finish::Rollback(Err(Refusal::WorkflowInitialStateProtected)),
                "policy" => Finish::Rollback(Err(Refusal::PolicyDependencyMismatch)),
                "exists" => Finish::Rollback(Err(Refusal::WorkflowExists)),
                "unknown" => Finish::Rollback(Err(Refusal::WorkflowUnknown)),
                _ => return Err(unavailable(CATEGORY, "POSTGRES_INTEGRITY")),
            })
        })
    }

    fn promotion_receipt(
        &self,
        tenant: &str,
        key: &str,
    ) -> Result<Option<(String, PromotionOutcome)>, StoreError> {
        self.read_promotion(tenant, key)
    }

    fn verified_promotion_receipt(
        &self,
        verified: &writ_broker::ingress::VerifiedRequest,
        tenant: &str,
        key: &str,
    ) -> Result<Result<Option<(String, PromotionOutcome)>, Refusal>, StoreError> {
        self.read_verified_promotion(verified, tenant, key)
    }

    fn promote(
        &self,
        intent: &PromotionIntent<'_>,
    ) -> Result<Result<PromotionOutcome, Refusal>, TxFailure> {
        self.commit_promotion(intent)
    }

    fn publish_evaluator(
        &self,
        change: &AdminChange<'_>,
    ) -> Result<Result<(), Refusal>, TxFailure> {
        self.commit_evaluator(change)
    }
}
