use super::PostgresLedger;
use crate::{driver_error, unavailable, write_transaction, Finish};
use writ_broker::grants::{
    GrantInsert, NewGrant, ReceiptStatus, ReserveOutcome, ReserveRequest, StoredReceipt,
};
use writ_broker::refusal::Refusal;
use writ_broker::store::{GrantLedger, StoreError, TxFailure, TxStage};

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
            Err(unavailable(
                CATEGORY,
                "POSTGRES_EXECUTION_AUTHORITY_UNAVAILABLE",
            ))
        })
    }
}
