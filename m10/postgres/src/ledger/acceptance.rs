use super::PostgresLedger;
use crate::{driver_error, unavailable, write_transaction, Finish};
use std::collections::{BTreeMap, BTreeSet};
use writ_broker::refusal::{ConflictStage, Refusal};
use writ_broker::store::{TxFailure, TxStage};
use writ_broker::workflow::{AdminChange, AdminRequest, VersionedAcceptancePolicyLedger};
use writ_broker::writ_kernel::json::{self, Value};

impl VersionedAcceptancePolicyLedger for PostgresLedger {
    fn publish_acceptance_policy(
        &self,
        expected: i64,
        change: &AdminChange<'_>,
    ) -> Result<Result<i64, Refusal>, TxFailure> {
        const CATEGORY: &str = "transaction acceptance_policy";
        let AdminRequest::ActivateAcceptancePolicy {
            tenant_id,
            project_id,
            effect_prerequisites,
            ..
        } = change.request()
        else {
            return Ok(Err(Refusal::AdminRequestInvalid));
        };
        if tenant_id != self.binding.tenant() || project_id != self.binding.project() {
            return Ok(Err(Refusal::RequestScopeMismatch));
        }
        let mut by_kind: BTreeMap<&str, BTreeSet<String>> = BTreeMap::new();
        for (kind, states) in effect_prerequisites {
            by_kind
                .entry(kind)
                .or_default()
                .extend(states.iter().cloned());
        }
        let map = Value::Obj(
            by_kind
                .into_iter()
                .map(|(k, states)| {
                    (
                        k.to_string(),
                        Value::Arr(states.into_iter().map(Value::Str).collect()),
                    )
                })
                .collect(),
        );
        let Some(requirements) = change.requirements_text() else {
            return Ok(Err(Refusal::AdminRequestInvalid));
        };
        let prerequisites = json::canonical(&map).map_err(|_| {
            TxFailure::new(TxStage::Body, unavailable(CATEGORY, "POSTGRES_INTEGRITY"))
        })?;
        let operator = change.operator();
        let epoch = Some(self.epoch);
        let [tenant, project, source, staged, epoch] = self.binding.params(&epoch);
        let mut client = self
            .client
            .lock()
            .map_err(|_| TxFailure::new(TxStage::Begin, unavailable(CATEGORY, "POSTGRES_LOCK")))?;
        write_transaction(&mut client, CATEGORY, |tx| {
            let decode = |error| driver_error(CATEGORY, &error);
            let row = tx.query_one("SELECT * FROM writ_ledger.publish_acceptance_policy($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13)",
                &[tenant,project,source,staged,epoch,&expected,&requirements,&prerequisites,&change.at().to_string(),&operator.id,&operator.issuer,&operator.channel,&operator.evidence_ref]).map_err(decode)?;
            self.verify_epoch(row.try_get("epoch").map_err(decode)?)?;
            let revision = row.try_get("revision").map_err(decode)?;
            Ok(
                match row
                    .try_get::<_, Option<bool>>("committed")
                    .map_err(decode)?
                {
                    Some(true) => Finish::Commit(Ok(revision)),
                    Some(false) => Finish::Rollback(Ok(revision)),
                    None => Finish::Rollback(Err(Refusal::RevisionConflict(
                        ConflictStage::StoredRevision,
                    ))),
                },
            )
        })
    }
}
