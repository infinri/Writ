use super::PostgresLedger;
use crate::{driver_error, unavailable, write_transaction, Finish};
use writ_broker::authorize::{Authorized, UseTimeStatus};
use writ_broker::grants::{
    EffectContext, GrantInsert, GrantUse, NewGrant, ReceiptStatus, ReserveOutcome, ReserveRequest,
    StoredReceipt,
};
use writ_broker::policy::SharedPolicy;
use writ_broker::refusal::Refusal;
use writ_broker::store::{GrantLedger, StoreError, TxFailure, TxStage};
use writ_broker::writ_kernel::decision::Policy;

enum M4Use {
    Reserved(ReserveOutcome),
    Dispatched(writ_broker::execute::Dispatched),
}

impl PostgresLedger {
    // Called only with the broker's guard-bound reservation or dispatch.
    #[allow(clippy::too_many_arguments)]
    fn use_m4_grant(
        &self,
        tx: &mut postgres::Transaction<'_>,
        phase: &str,
        effect: &EffectContext<'_>,
        key: &str,
        verified: &writ_broker::ingress::VerifiedRequest,
        seal: (
            &writ_broker::keys::KeyId,
            &writ_broker::keys::MaterialDigest,
        ),
        grant: &GrantUse,
    ) -> Result<Result<M4Use, Refusal>, StoreError> {
        const CATEGORY: &str = "transaction m4_grant_use";
        let epoch = Some(self.epoch);
        let [tenant, project, source, staged, epoch] = self.binding.params(&epoch);
        let body = writ_broker::writ_kernel::json::canonical(verified.request())
            .map_err(|_| unavailable(CATEGORY, "POSTGRES_INTEGRITY"))?;
        // A delegated projection carries the outer envelope's fingerprint.
        // Its inner action must never use an ordinary approval.
        if writ_broker::writ_kernel::json::Digest::of_bytes(body.as_bytes()).as_str()
            != verified.fingerprint().as_str()
        {
            return Ok(Err(Refusal::GrantMismatch));
        }
        let decode = |error| driver_error(CATEGORY, &error);
        let row = tx
            .query_one(
                "SELECT * FROM writ_ledger.use_m4_grant(
              $1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18)",
                &[
                    tenant,
                    project,
                    source,
                    staged,
                    epoch,
                    &seal.0.as_str(),
                    &seal.1.as_str(),
                    &key,
                    &body,
                    &effect.kind,
                    &effect.authorization_bundle_sha,
                    &grant.label(),
                    &phase,
                    &grant.expected_binding(),
                    &grant.realm_scope().0,
                    &grant.agent().map(|agent| agent.subject.as_str()),
                    &grant.observed_at().to_string(),
                    &effect.state_revision,
                ],
            )
            .map_err(decode)?;
        self.verify_epoch(row.try_get("epoch").map_err(decode)?)?;
        let outcome = row.try_get::<_, &str>("outcome").map_err(decode)?;
        Ok(match outcome {
            "reserved" => Ok(M4Use::Reserved(ReserveOutcome::Reserved)),
            "resumed" => Ok(M4Use::Reserved(ReserveOutcome::Resumed)),
            "dispatched" => {
                let number: i64 = row.try_get("permit_number").map_err(decode)?;
                let expires: &str = row.try_get("grant_expires_at").map_err(decode)?;
                let integrity = || unavailable(CATEGORY, "POSTGRES_INTEGRITY");
                let grant_expires_at =
                    writ_broker::store::Timestamp::parse_rfc3339(expires).ok_or_else(integrity)?;
                let permit_number = u64::try_from(number)
                    .ok()
                    .filter(|n| *n > 0)
                    .ok_or_else(integrity)?;
                Ok(M4Use::Dispatched(writ_broker::execute::Dispatched {
                    permit_number,
                    grant_expires_at: Some(grant_expires_at),
                }))
            }
            "seal" => Err(Refusal::IngressUnauthenticated),
            "conflict" => Err(Refusal::IdempotencyConflict),
            "unknown" => Err(Refusal::GrantUnknown),
            "workflow_unknown" => Err(Refusal::WorkflowUnknown),
            "revision" => Err(Refusal::RevisionConflict(
                writ_broker::refusal::ConflictStage::Transaction,
            )),
            "revoked" => Err(Refusal::Approval(
                writ_broker::approval::ApprovalCode::GrantRevoked,
            )),
            "mismatch" => Err(Refusal::GrantMismatch),
            "agent" => Err(Refusal::GrantAgentMismatch),
            "expired" => Err(Refusal::GrantExpired),
            "exhausted" => Err(Refusal::GrantExhausted),
            "quota" => return Err(unavailable(CATEGORY, "POSTGRES_QUOTA_EXCEEDED")),
            "authority" => {
                return Err(unavailable(
                    CATEGORY,
                    "POSTGRES_EXECUTION_AUTHORITY_UNAVAILABLE",
                ))
            }
            _ => return Err(unavailable(CATEGORY, "POSTGRES_INTEGRITY")),
        })
    }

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
            authorized.verified(),
            authorized.decision().state_revision.get(),
            authorized.policy_bundle_sha(),
        )
    }

    #[allow(clippy::too_many_arguments)]
    fn dispatch_allow(
        &self,
        tenant_id: &str,
        project_id: &str,
        idempotency_key: &str,
        verified: &writ_broker::ingress::VerifiedRequest,
        revision: i64,
        policy: &str,
    ) -> Result<Result<u64, Refusal>, TxFailure> {
        const CATEGORY: &str = "transaction dispatch";
        if tenant_id != self.binding.tenant() || project_id != self.binding.project() {
            return Ok(Err(Refusal::RequestScopeMismatch));
        }
        let body = writ_broker::writ_kernel::json::canonical(verified.request()).map_err(|_| {
            TxFailure::new(TxStage::Body, unavailable(CATEGORY, "POSTGRES_INTEGRITY"))
        })?;
        if writ_broker::writ_kernel::json::Digest::of_bytes(body.as_bytes()).as_str()
            != verified.fingerprint().as_str()
        {
            return Ok(Err(Refusal::IngressUnauthenticated));
        }
        let Some((key, material)) = verified.seal_key() else {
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
                "SELECT * FROM writ_ledger.dispatch_sealed_allow($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)",
                &[tenant, project, source, staged, epoch, &key.as_str(), &material.as_str(),
                  &idempotency_key, &body, &policy,&revision],
            ).map_err(decode)?;
            self.verify_epoch(row.try_get("epoch").map_err(decode)?)?;
            match row.try_get::<_, Option<&str>>("outcome").map_err(decode)? {
                Some("seal") => Ok(Finish::Rollback(Err(Refusal::IngressUnauthenticated))),
                Some("revision") => Ok(Finish::Rollback(Err(Refusal::RevisionConflict(
                    writ_broker::refusal::ConflictStage::Transaction,
                )))),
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
        let protection = match policy.policy() {
            Policy::Loaded(bundle) => bundle.protection(),
            _ => None,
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
            let revision: i64 = row.try_get("revision").map_err(decode)?;
            let committed: Option<bool> = row.try_get("committed").map_err(decode)?;
            if committed.is_some() {
                if let Some(protection) = protection {
                    use writ_broker::writ_kernel::json;
                    let edges = json::Value::Arr(
                        protection
                            .protected_transitions
                            .iter()
                            .map(|edge| {
                                json::obj([
                                    ("from_state", json::s(&edge.from_state)),
                                    ("to_state", json::s(&edge.to_state)),
                                ])
                            })
                            .collect(),
                    );
                    let canonical = json::canonical(&edges)
                        .map_err(|_| unavailable(CATEGORY, "POSTGRES_INTEGRITY"))?;
                    let result = tx.query_one("SELECT writ_ledger.bind_workflow_protection($1,$2,$3,$4,$5,$6,$7,$8,$9)",
                        &[tenant,project,source,staged,epoch,&revision,&current,&protection.protected_to_states,&canonical]).map_err(decode)?;
                    if !result.try_get::<_, bool>(0).map_err(decode)? {
                        return Err(unavailable(CATEGORY, "POSTGRES_POLICY_CONFLICT"));
                    }
                }
            }
            Ok(match committed {
                Some(true) => Finish::Commit(Some(revision)),
                Some(false) if protection.is_some() => Finish::Commit(Some(revision)),
                Some(false) => Finish::Rollback(Some(revision)),
                None => Finish::Rollback(None),
            })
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
            let workflow =
                match writ_broker::execute::execution_workflow(request.verified().request()) {
                    Ok(key) => key,
                    Err(reason) => return Ok(Finish::Rollback(Err(reason))),
                };
            let stored = workflow
                .as_ref()
                .map(|key| self.read_workflow_locked(tx, key))
                .transpose()?
                .flatten();
            let required_states = policy
                .try_get::<_, Option<Vec<String>>>("states")
                .map_err(decode)?
                .unwrap_or_default();
            let stored_revision = stored.as_ref().map(|row| row.revision);
            if !required_states.is_empty() {
                let view = writ_broker::grants::PrerequisiteView {
                    required_states,
                    acceptance_policy_bundle_sha: policy.try_get("policy_sha").map_err(decode)?,
                    workflow: stored,
                };
                if let Err(reason) = request.check_prerequisite(&view) {
                    return Ok(Finish::Rollback(Err(reason)));
                }
            }
            if workflow.is_some() {
                let Some(revision) = stored_revision else {
                    return Ok(Finish::Rollback(Err(Refusal::WorkflowUnknown)));
                };
                if revision != request.effect().state_revision {
                    return Ok(Finish::Rollback(Err(Refusal::RevisionConflict(
                        writ_broker::refusal::ConflictStage::Transaction,
                    ))));
                }
            } else if !request.independent_of_workflow_state()
                && request.effect().state_revision != 0
            {
                return Err(unavailable(
                    CATEGORY,
                    "POSTGRES_EXECUTION_AUTHORITY_UNAVAILABLE",
                ));
            }
            if let Some(grant) = request.grant() {
                return match self.use_m4_grant(
                    tx,
                    "reserve",
                    request.effect(),
                    request.idempotency_key(),
                    request.verified(),
                    (id, digest),
                    grant,
                )? {
                    Ok(M4Use::Reserved(result)) => Ok(Finish::Commit(Ok(result))),
                    Ok(M4Use::Dispatched(_)) => Err(unavailable(CATEGORY, "POSTGRES_INTEGRITY")),
                    Err(reason) => Ok(Finish::Rollback(Err(reason))),
                };
            }
            let row = {
                let body = writ_broker::writ_kernel::json::canonical(request.verified().request())
                    .map_err(|_| unavailable(CATEGORY,"POSTGRES_INTEGRITY"))?;
                if writ_broker::writ_kernel::json::Digest::of_bytes(body.as_bytes()).as_str() != request.fingerprint() {
                    return Ok(Finish::Rollback(Err(Refusal::IngressUnauthenticated)));
                }
                tx.query_one("SELECT * FROM writ_ledger.reserve_sealed_allow($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)",
                    &[tenant,project,source,staged,epoch,&id.as_str(),&digest.as_str(),&request.idempotency_key(),&body,&request.effect().authorization_bundle_sha,&request.effect().state_revision])
            }.map_err(decode)?;
            self.verify_epoch(row.try_get("epoch").map_err(decode)?)?;
            match row.try_get::<_, Option<&str>>("outcome").map_err(decode)? {
                Some("revision") => Ok(Finish::Rollback(Err(Refusal::RevisionConflict(
                    writ_broker::refusal::ConflictStage::Transaction,
                )))),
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
        let effect = intent.effect();
        if let Some(grant) = intent.grant() {
            const CATEGORY: &str = "transaction dispatch";
            if (intent.tenant_id(), effect.project_id)
                != (self.binding.tenant(), self.binding.project())
            {
                return Ok(Err(Refusal::RequestScopeMismatch));
            }
            let Some(seal) = intent.seal_key() else {
                return Ok(Err(Refusal::IngressUnauthenticated));
            };
            let mut client = self.client.lock().map_err(|_| {
                TxFailure::new(TxStage::Begin, unavailable(CATEGORY, "POSTGRES_LOCK"))
            })?;
            return write_transaction(&mut client, CATEGORY, |tx| {
                match self.use_m4_grant(
                    tx,
                    "dispatch",
                    effect,
                    intent.idempotency_key(),
                    intent.verified(),
                    seal,
                    grant,
                )? {
                    Ok(M4Use::Dispatched(result)) => Ok(Finish::Commit(Ok(result))),
                    Ok(M4Use::Reserved(_)) => Err(unavailable(CATEGORY, "POSTGRES_INTEGRITY")),
                    Err(reason) => Ok(Finish::Rollback(Err(reason))),
                }
            });
        }
        self.dispatch_allow(
            intent.tenant_id(),
            effect.project_id,
            intent.idempotency_key(),
            intent.verified(),
            effect.state_revision,
            effect.authorization_bundle_sha,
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
