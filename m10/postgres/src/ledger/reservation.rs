use super::PostgresLedger;
use crate::{driver_error, unavailable, write_transaction, Finish};
use writ_broker::authorize::{Authorized, UseTimeStatus};
use writ_broker::grants::{
    GrantInsert, NewGrant, ReceiptStatus, ReserveOutcome, ReserveRequest, StoredReceipt,
};
use writ_broker::policy::SharedPolicy;
use writ_broker::refusal::Refusal;
use writ_broker::store::{GrantLedger, StoreError, TxFailure, TxStage};
use writ_broker::writ_kernel::decision::Policy;

impl PostgresLedger {
    /// Commit a fresh grantless ALLOW dispatch for an already reserved request.
    /// The returned number identifies durable intent only. The separately
    /// admitted sink still authenticates the J-3 permit and its issuing epoch.
    /// A lost acknowledgement must be discovered; this method never redispatches.
    pub fn dispatch_reserved_allow(
        &self,
        authorized: &Authorized<'_>,
    ) -> Result<Result<u64, Refusal>, TxFailure> {
        let request = authorized.request();
        if authorized.status() != UseTimeStatus::Allow {
            return Ok(Err(Refusal::ApprovalRequired));
        }
        self.dispatch_allow(
            &request.tenant_id,
            &request.project_id,
            &request.idempotency_key,
            authorized.verified().fingerprint().as_str(),
            &request.action.kind,
            authorized.policy_bundle_sha(),
            authorized.verified().seal_key(),
        )
    }

    #[allow(clippy::too_many_arguments)]
    fn dispatch_allow(
        &self,
        tenant_id: &str,
        project_id: &str,
        idempotency_key: &str,
        fingerprint: &str,
        kind: &str,
        policy: &str,
        seal: Option<(
            &writ_broker::keys::KeyId,
            &writ_broker::keys::MaterialDigest,
        )>,
    ) -> Result<Result<u64, Refusal>, TxFailure> {
        const CATEGORY: &str = "transaction dispatch";
        if tenant_id != self.binding.tenant() || project_id != self.binding.project() {
            return Ok(Err(Refusal::RequestScopeMismatch));
        }
        let Some((key, material)) = seal else {
            return Ok(Err(Refusal::IngressUnauthenticated));
        };
        let mut client = self
            .client
            .lock()
            .map_err(|_| TxFailure::new(TxStage::Begin, unavailable(CATEGORY, "POSTGRES_LOCK")))?;
        let epoch = Some(self.epoch);
        let [tenant, project, source, staged, epoch] = self.binding.params(&epoch);
        write_transaction(&mut client, CATEGORY, |tx| {
            let decode = |error| driver_error(CATEGORY, &error);
            let row = tx.query_one(
                "SELECT * FROM writ_ledger.dispatch_reserved_allow($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)",
                &[tenant, project, source, staged, epoch, &key.as_str(), &material.as_str(),
                  &idempotency_key, &fingerprint, &kind, &policy],
            ).map_err(decode)?;
            self.verify_epoch(row.try_get("epoch").map_err(decode)?)?;
            match row.try_get::<_, Option<&str>>("outcome").map_err(decode)? {
                Some("seal") => Ok(Finish::Rollback(Err(Refusal::IngressUnauthenticated))),
                Some("conflict") => Err(unavailable(CATEGORY, StoreError::STATE_CONFLICT)),
                Some("authority") => Err(unavailable(
                    CATEGORY,
                    "POSTGRES_EXECUTION_AUTHORITY_UNAVAILABLE",
                )),
                Some("dispatched") => {
                    let number: i64 = row.try_get("permit_number").map_err(decode)?;
                    let permit = u64::try_from(number)
                        .ok()
                        .filter(|value| *value > 0)
                        .ok_or_else(|| unavailable(CATEGORY, "POSTGRES_INTEGRITY"))?;
                    Ok(Finish::Commit(Ok(permit)))
                }
                _ => Err(unavailable(CATEGORY, "POSTGRES_INTEGRITY")),
            }
        })
    }

    /// Publish the bundle selected by the governed deployment's trusted policy
    /// source. The scope-specific SQL custodian login is mandatory. Unavailable
    /// or rejected policy may only withdraw authority. Workers cannot publish.
    pub fn publish_current_authorization(
        &self,
        policy: &SharedPolicy<'_>,
        expected_bundle: Option<&str>,
        expected_revision: i64,
    ) -> Result<Option<i64>, TxFailure> {
        const CATEGORY: &str = "transaction policy_authority";
        let current = match policy.policy() {
            Policy::Loaded(bundle) => Some(bundle.sha.as_str()),
            Policy::Rejected | Policy::Absent => None,
        };
        if expected_revision < 0 || expected_revision == i64::MAX || current != expected_bundle {
            return Ok(None);
        }
        let epoch = Some(self.epoch);
        let [tenant, project, source, staged, epoch] = self.binding.params(&epoch);
        let mut client = self
            .client
            .lock()
            .map_err(|_| TxFailure::new(TxStage::Begin, unavailable(CATEGORY, "POSTGRES_LOCK")))?;
        write_transaction(&mut client, CATEGORY, |tx| {
            let decode = |error| driver_error(CATEGORY, &error);
            let row = tx
                .query_one(
                    "SELECT * FROM writ_ledger.publish_authorization($1,$2,$3,$4,$5,$6,$7)",
                    &[
                        tenant,
                        project,
                        source,
                        staged,
                        epoch,
                        &expected_revision,
                        &current,
                    ],
                )
                .map_err(decode)?;
            self.verify_epoch(row.try_get("epoch").map_err(decode)?)?;
            let revision = row.try_get("revision").map_err(decode)?;
            Ok(
                match row
                    .try_get::<_, Option<bool>>("committed")
                    .map_err(decode)?
                {
                    Some(true) => Finish::Commit(Some(revision)),
                    Some(false) => Finish::Rollback(Some(revision)),
                    None => Finish::Rollback(None),
                },
            )
        })
    }
}

impl GrantLedger for PostgresLedger {
    fn insert_grant(&self, _grant: &NewGrant) -> Result<GrantInsert, StoreError> {
        // The approval ceremony is the only permitted issuer (D-042 X1).
        self.floor().map(|_| GrantInsert::Refused)
    }

    fn reserve(
        &self,
        request: &ReserveRequest<'_>,
    ) -> Result<Result<ReserveOutcome, Refusal>, TxFailure> {
        const CATEGORY: &str = "transaction reserve";
        if request.tenant_id() != self.binding.tenant()
            || request.effect().project_id != self.binding.project()
        {
            return Ok(Err(Refusal::RequestScopeMismatch));
        }
        let Some((id, digest)) = request.seal_key() else {
            return Ok(Err(Refusal::IngressUnauthenticated));
        };
        let mut client = self
            .client
            .lock()
            .map_err(|_| TxFailure::new(TxStage::Begin, unavailable(CATEGORY, "POSTGRES_LOCK")))?;
        let epoch = Some(self.epoch);
        let [tenant, project, source, staged, epoch] = self.binding.params(&epoch);
        write_transaction(&mut client, CATEGORY, |tx| {
            let decode = |error| driver_error(CATEGORY, &error);
            let row = tx
                .query_one(
                    "SELECT * FROM writ_ledger.read_sealed_receipt($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)",
                    &[
                        tenant,
                        project,
                        source,
                        staged,
                        epoch,
                        &id.as_str(),
                        &digest.as_str(),
                        &request.idempotency_key(),
                        &request.fingerprint(),
                        &request.grant_label(),
                    ],
                )
                .map_err(decode)?;
            self.verify_epoch(row.try_get("epoch").map_err(decode)?)?;
            if !row.try_get::<_, bool>("seal_current").map_err(decode)? {
                return Ok(Finish::Rollback(Err(Refusal::IngressUnauthenticated)));
            }
            if row.try_get::<_, bool>("occupied").map_err(decode)? {
                let Some(status) = row.try_get::<_, Option<&str>>("status").map_err(decode)? else {
                    return Ok(Finish::Rollback(Err(Refusal::IdempotencyConflict)));
                };
                let receipt = StoredReceipt {
                    status: ReceiptStatus::parse(status)
                        .ok_or_else(|| unavailable(CATEGORY, "POSTGRES_INTEGRITY"))?,
                    fingerprint: row.try_get("fingerprint").map_err(decode)?,
                    grant_label: row.try_get("grant_label").map_err(decode)?,
                };
                // A prior terminal receipt supplies an outcome, never a new
                // grant use, quota charge, permit or dispatch. A reserved
                // receipt would need fresh workflow and approval facts.
                match request.existing(&receipt) {
                    Ok(ReserveOutcome::Resumed) => (),
                    outcome => return Ok(Finish::Rollback(outcome)),
                }
            }
            // Terminal outcomes above are immutable. A new or resumed use must
            // see the current admission's independently published requirements.
            let policy = tx
                .query_one(
                    "SELECT * FROM writ_ledger.read_acceptance_prerequisites($1,$2,$3,$4,$5,$6)",
                    &[
                        tenant,
                        project,
                        source,
                        staged,
                        epoch,
                        &request.effect().kind,
                    ],
                )
                .map_err(decode)?;
            self.verify_epoch(policy.try_get("epoch").map_err(decode)?)?;
            if let Some(required_states) = policy
                .try_get::<_, Option<Vec<String>>>("states")
                .map_err(decode)?
            {
                let effect = request.effect();
                if !required_states.is_empty()
                    && [
                        effect.workflow_id,
                        effect.artifact_snapshot_id,
                        effect.artifact_digest,
                        effect.promotion_receipt_id,
                    ]
                    .contains(&None)
                {
                    return Ok(Finish::Rollback(Err(Refusal::PromotionReceiptInvalid)));
                }
            }
            if request.grant_label().is_some() || !request.independent_of_workflow_state() {
                return Err(unavailable(
                    CATEGORY,
                    "POSTGRES_EXECUTION_AUTHORITY_UNAVAILABLE",
                ));
            }
            let row = tx
                .query_one(
                    "SELECT * FROM writ_ledger.reserve_allowed($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)",
                    &[
                        tenant,
                        project,
                        source,
                        staged,
                        epoch,
                        &id.as_str(),
                        &digest.as_str(),
                        &request.idempotency_key(),
                        &request.fingerprint(),
                        &request.effect().kind,
                        &request.effect().authorization_bundle_sha,
                    ],
                )
                .map_err(decode)?;
            self.verify_epoch(row.try_get("epoch").map_err(decode)?)?;
            match row.try_get::<_, Option<&str>>("outcome").map_err(decode)? {
                Some("reserved") => Ok(Finish::Commit(Ok(ReserveOutcome::Reserved))),
                Some("resumed") => Ok(Finish::Commit(Ok(ReserveOutcome::Resumed))),
                Some("seal") => Ok(Finish::Rollback(Err(Refusal::IngressUnauthenticated))),
                Some("conflict") => Ok(Finish::Rollback(Err(Refusal::IdempotencyConflict))),
                Some("quota") => Err(unavailable(CATEGORY, "POSTGRES_QUOTA_EXCEEDED")),
                Some("authority") => Err(unavailable(
                    CATEGORY,
                    "POSTGRES_EXECUTION_AUTHORITY_UNAVAILABLE",
                )),
                _ => Err(unavailable(CATEGORY, "POSTGRES_INTEGRITY")),
            }
        })
    }
}

impl writ_broker::store::ExecuteLedger for PostgresLedger {
    fn dispatch(
        &self,
        intent: &writ_broker::execute::DispatchIntent<'_>,
    ) -> Result<Result<writ_broker::execute::Dispatched, Refusal>, TxFailure> {
        if intent.grant_label().is_some() {
            return Err(TxFailure::new(
                TxStage::Body,
                unavailable(
                    "transaction dispatch",
                    "POSTGRES_EXECUTION_AUTHORITY_UNAVAILABLE",
                ),
            ));
        }
        let effect = intent.effect();
        self.dispatch_allow(
            intent.tenant_id(),
            effect.project_id,
            intent.idempotency_key(),
            intent.fingerprint(),
            effect.kind,
            effect.authorization_bundle_sha,
            intent.seal_key(),
        )
        .map(|result| {
            result.map(|permit_number| writ_broker::execute::Dispatched {
                permit_number,
                grant_expires_at: None,
            })
        })
    }

    fn observe_effect(
        &self,
        observation: &writ_broker::execute::Observation<'_>,
    ) -> Result<(), TxFailure> {
        PostgresLedger::observe_effect(self, observation)
    }

    fn pending_receipts(
        &self,
        gate: &writ_broker::policy::ExclusiveHold<'_>,
    ) -> Result<Vec<writ_broker::execute::PendingReceipt>, TxFailure> {
        PostgresLedger::pending_receipts(self, gate)
    }

    fn reconcile(
        &self,
        gate: &writ_broker::policy::ExclusiveHold<'_>,
        resolutions: &[writ_broker::execute::Resolution],
    ) -> Result<writ_broker::execute::Reconciled, TxFailure> {
        PostgresLedger::reconcile(self, gate, resolutions)
    }

    fn record_failure(
        &self,
        code: &str,
        record: &writ_broker::execute::FailureRecord,
    ) -> Result<(), StoreError> {
        PostgresLedger::record_failure(self, code, record)
    }

    fn record_approval_request(
        &self,
        request: &writ_broker::approval::ApprovalRequest,
    ) -> Result<writ_broker::approval_store::RequestRecorded, TxFailure> {
        PostgresLedger::record_approval_request(self, request)
    }
}
