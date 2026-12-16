//! A controlled transactional PostgreSQL target implementing the broker effect contract.
use std::sync::Mutex;

use crate::{
    connect, driver_error, read_transaction, unavailable, write_transaction, Finish,
    MigrationBinding,
};
use postgres::{Client, Config, Transaction};
use writ_broker::effects::{EffectAdapter, EffectEvidence, EffectResult, VerifiedEffect, Verify};
use writ_broker::execute::permit_id_for;
use writ_broker::refusal::Refusal;
use writ_broker::store::{StoreError, TxFailure, TxStage};

const CATEGORY: &str = "transaction effect_sink";

/// A scope-bound controlled adapter. The owner supplies the target routine and designates the sink.
/// The notification asks a separate bridge to discover a committed dispatch and register it.
/// The adapter always corroborates the registration in its own transaction before calling the target.
pub struct PostgresEffectAdapter<F> {
    client: Mutex<Client>,
    binding: MigrationBinding,
    epoch: i64,
    identity: String,
    notify: F,
}

impl<F> PostgresEffectAdapter<F>
where
    F: Fn(&str, &str) -> Result<(), StoreError> + Sync,
{
    /// Open the installed adapter's dedicated TLS/SCRAM login. Its provisioned scope, epoch,
    /// target and bridge are fixed at composition. No database credentials are accepted at effect time.
    pub fn connect_tls(
        config: &Config,
        ca: &[u8],
        binding: MigrationBinding,
        epoch: i64,
        identity: String,
        notify: F,
    ) -> Result<Self, StoreError> {
        if epoch <= 0 || identity.is_empty() {
            return Err(unavailable("open", "POSTGRES_SINK_IDENTITY"));
        }
        Ok(Self {
            client: Mutex::new(connect(config, ca)?),
            binding,
            epoch,
            identity,
            notify,
        })
    }

    pub(crate) fn bound_to(&self, binding: &MigrationBinding, epoch: i64) -> bool {
        self.epoch == epoch && self.binding == *binding
    }

    fn client(&self) -> Result<std::sync::MutexGuard<'_, Client>, TxFailure> {
        self.client
            .lock()
            .map_err(|_| TxFailure::new(TxStage::Begin, unavailable(CATEGORY, "POSTGRES_LOCK")))
    }

    fn verified_number(&self, effect: &VerifiedEffect) -> Result<i64, Refusal> {
        if effect.key_id().is_none() {
            return Err(Refusal::PermitInvalid);
        }
        if effect.tenant_id() != self.binding.tenant()
            || effect.request().get("project_id").and_then(|v| v.as_str())
                != Some(self.binding.project())
        {
            return Err(Refusal::PermitRequestMismatch);
        }
        number_for(effect.permit_id()).ok_or(Refusal::PermitInvalid)
    }

    fn lookup(
        &self,
        tx: &mut Transaction<'_>,
        num: i64,
        id: &str,
    ) -> Result<Option<EffectEvidence>, StoreError> {
        let epoch = Some(self.epoch);
        let [t, p, s, g, e] = self.binding.params(&epoch);
        let decode = |err| driver_error(CATEGORY, &err);
        let sql = "SELECT idempotency_key,fingerprint,outcome FROM writ_effect_sink.read_outcome($1,$2,$3,$4,$5,$6,$7)";
        let row = tx
            .query_opt(sql, &[t, p, s, g, e, &self.identity, &num])
            .map_err(decode)?
            .ok_or_else(|| unavailable(CATEGORY, "POSTGRES_SCOPE_UNAVAILABLE"))?;
        let result = match row.try_get::<_, Option<&str>>(2).map_err(decode)? {
            Some("applied") => EffectResult::Applied,
            Some("failed") => EffectResult::Failed,
            None => return Ok(None),
            _ => return Err(unavailable(CATEGORY, "POSTGRES_INTEGRITY")),
        };
        Ok(Some(EffectEvidence {
            permit_id: id.to_string(),
            tenant_id: self.binding.tenant().to_string(),
            idempotency_key: row.try_get(0).map_err(decode)?,
            request_fingerprint: row.try_get(1).map_err(decode)?,
            result,
            reason: None,
        }))
    }
}

fn number_for(id: &str) -> Option<i64> {
    let n: u64 = id.strip_prefix("permit-")?.parse().ok()?;
    if n == 0 || permit_id_for(n)?.as_str() != id {
        return None;
    }
    i64::try_from(n).ok()
}

impl<F> EffectAdapter for PostgresEffectAdapter<F>
where
    F: Fn(&str, &str) -> Result<(), StoreError> + Sync,
{
    fn apply(&self, verify: &mut Verify<'_>) -> Result<Result<EffectResult, Refusal>, TxFailure> {
        let mut client = self.client()?;
        write_transaction(&mut client, CATEGORY, |tx| {
            let effect = match verify() {
                Ok(effect) => effect,
                Err(r) => return Ok(Finish::Rollback(Err(r))),
            };
            let num = match self.verified_number(&effect) {
                Ok(n) => n,
                Err(r) => return Ok(Finish::Rollback(Err(r))),
            };
            let key = effect.idempotency_key();
            let fp = effect.request_fingerprint();
            if self.lookup(tx, num, effect.permit_id())?.is_some() {
                return Ok(Finish::Rollback(Err(Refusal::PermitReplayed)));
            }
            (self.notify)(key, fp)?;
            let epoch = Some(self.epoch);
            let [t, p, s, g, e] = self.binding.params(&epoch);
            let decode = |err| driver_error(CATEGORY, &err);
            let claimed: bool = tx
                .query_one(
                    "SELECT writ_effect_sink.claim_bound($1,$2,$3,$4,$5,$6,$7,$8,$9)",
                    &[t, p, s, g, e, &num, &key, &fp, &self.identity],
                )
                .and_then(|row| row.try_get(0))
                .map_err(decode)?;
            if !claimed {
                let refusal = if self.lookup(tx, num, effect.permit_id())?.is_some() {
                    Refusal::PermitReplayed
                } else {
                    Refusal::ReconciliationRequired
                };
                return Ok(Finish::Rollback(Err(refusal)));
            }
            // A function executes inside this transaction. Its target schema and authority are installed
            // by the separate owner. It returns false for a consumed failure with no applied effect.
            let mut target = tx.transaction().map_err(decode)?;
            let applied: bool = target
                .query_one(
                    "SELECT writ_effect_target.apply($1,$2::text::jsonb)",
                    &[&num, &effect.request().to_json_text()],
                )
                .and_then(|row| row.try_get(0))
                .map_err(decode)?;
            let (status, result) = if applied {
                target.commit().map_err(decode)?;
                ("applied", EffectResult::Applied)
            } else {
                target.rollback().map_err(decode)?;
                ("failed", EffectResult::Failed)
            };
            let settled: bool = tx
                .query_one(
                    "SELECT writ_effect_sink.settle($1,$2,$3,$4,$5,$6,$7,$8,$9)",
                    &[t, p, s, g, e, &num, &key, &fp, &status],
                )
                .and_then(|row| row.try_get(0))
                .map_err(decode)?;
            if !settled {
                return Err(unavailable(CATEGORY, "POSTGRES_INTEGRITY"));
            }
            Ok(Finish::Commit(Ok(result)))
        })
    }

    fn inspect(
        &self,
        verify: &mut Verify<'_>,
    ) -> Result<Result<Option<EffectEvidence>, Refusal>, TxFailure> {
        let mut client = self.client()?;
        read_transaction(&mut client, CATEGORY, |tx| {
            let effect = match verify() {
                Ok(v) => v,
                Err(r) => return Ok(Err(r)),
            };
            let num = match self.verified_number(&effect) {
                Ok(v) => v,
                Err(r) => return Ok(Err(r)),
            };
            let outcome = self.lookup(tx, num, effect.permit_id())?;
            if outcome.as_ref().is_some_and(|ev| {
                !ev.binds(
                    effect.tenant_id(),
                    effect.idempotency_key(),
                    effect.request_fingerprint(),
                )
            }) {
                return Ok(Err(Refusal::PermitRequestMismatch));
            }
            Ok(Ok(outcome))
        })
    }

    fn evidence(&self, id: &str) -> Result<Option<EffectEvidence>, TxFailure> {
        let mut client = self.client()?;
        read_transaction(&mut client, CATEGORY, |tx| match number_for(id) {
            Some(num) => self.lookup(tx, num, id),
            None => Ok(None),
        })
    }
}
