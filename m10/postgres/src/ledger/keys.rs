use postgres::types::{FromSqlOwned, ToSql};
use writ_broker::keys::{
    Admission, KeyId, KeyPurpose, KeyRegistry, KeyRevocation, KeyRevocations, KeysUnavailable,
    MaterialDigest, OsActor,
};
use writ_broker::store::Timestamp;

use super::PostgresLedger;
use crate::{driver_error, write_transaction, Finish};

impl PostgresLedger {
    // The SQL routines acquire the scope and registry locks, including for a
    // lookup. Read the one fenced result before allowing the transaction to commit.
    fn key_operation<T: FromSqlOwned>(
        &self,
        operation: &str,
        sql: &str,
        arguments: &[&(dyn ToSql + Sync)],
    ) -> Result<T, KeysUnavailable> {
        let epoch = Some(self.epoch);
        let mut parameters = self.binding.params(&epoch).to_vec();
        parameters.extend_from_slice(arguments);
        let mut client = self
            .client
            .session(operation)
            .map_err(|_| KeysUnavailable)?;
        write_transaction(&mut client, operation, |tx| {
            let row = tx
                .query_one(sql, &parameters)
                .map_err(|error| driver_error(operation, &error))?;
            let stored = row
                .try_get(0)
                .map_err(|error| driver_error(operation, &error))?;
            self.verify_epoch(stored)?;
            row.try_get(1)
                .map(Finish::Commit)
                .map_err(|error| driver_error(operation, &error))
        })
        .map_err(|_| KeysUnavailable)
    }

    fn record_key_revocation(
        &self,
        id: Option<&KeyId>,
        material: &MaterialDigest,
        purpose: KeyPurpose,
        at: Timestamp,
        actor: &OsActor,
        reason: &str,
    ) -> Result<(), KeysUnavailable> {
        if reason.is_empty() || reason.len() > 512 || reason.contains('\0') {
            return Err(KeysUnavailable);
        }
        let recorded: bool = self.key_operation(
            "transaction key_revoke",
            "SELECT epoch, recorded FROM writ_ledger.revoke_key($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)",
            &[&id.map(KeyId::as_str), &purpose.as_str(), &material.as_str(), &at.to_string(),
              &actor.document().ok_or(KeysUnavailable)?, &reason],
        )?;
        recorded.then_some(()).ok_or(KeysUnavailable)
    }

    /// Revoke a digest under its registered purpose, or preemptively before
    /// registration, under the database's registry custodian grant.
    pub fn revoke_key_material(
        &self,
        material: &MaterialDigest,
        purpose: KeyPurpose,
        at: Timestamp,
        actor: &OsActor,
        reason: &str,
    ) -> Result<(), KeysUnavailable> {
        self.record_key_revocation(None, material, purpose, at, actor, reason)
    }
}

impl KeyRevocations for &PostgresLedger {
    fn is_revoked(&self, id: &KeyId, material: &MaterialDigest) -> Result<bool, KeysUnavailable> {
        KeyRevocations::is_revoked(*self, id, material)
    }
}

impl KeyRevocations for PostgresLedger {
    fn is_revoked(&self, id: &KeyId, material: &MaterialDigest) -> Result<bool, KeysUnavailable> {
        self.key_operation(
            "transaction key_revocation_lookup",
            "SELECT epoch, revoked FROM writ_ledger.key_revoked($1,$2,$3,$4,$5,$6,$7)",
            &[&id.as_str(), &material.as_str()],
        )
    }
}

impl KeyRegistry for &PostgresLedger {
    fn admit(
        &mut self,
        id: &KeyId,
        purpose: KeyPurpose,
        material: &MaterialDigest,
    ) -> Result<Admission, KeysUnavailable> {
        let outcome: String = self.key_operation(
            "transaction key_admit",
            "SELECT epoch, outcome FROM writ_ledger.admit_key($1,$2,$3,$4,$5,$6,$7,$8)",
            &[&id.as_str(), &purpose.as_str(), &material.as_str()],
        )?;
        match outcome.as_str() {
            "admitted" => Ok(Admission::Admitted),
            "revoked" => Ok(Admission::Revoked),
            "id_conflict" => Ok(Admission::IdConflict),
            "material_conflict" => Ok(Admission::MaterialConflict),
            _ => Err(KeysUnavailable),
        }
    }

    fn revoke(&mut self, revocation: KeyRevocation) -> Result<(), KeysUnavailable> {
        let actor = OsActor::from_document(&revocation.actor).ok_or(KeysUnavailable)?;
        self.record_key_revocation(
            Some(&revocation.key_id),
            &revocation.material,
            revocation.purpose,
            revocation.revoked_at,
            &actor,
            &revocation.reason,
        )
    }
}
