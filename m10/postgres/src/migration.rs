use postgres::types::ToSql;
use postgres::{Client, Config, Row};
use writ_broker::store::{StoreError, TxFailure};

use crate::{connect, driver_error, read_transaction, unavailable, write_transaction, Finish};

/// One exact migration identity from an independently verified inventory.
///
/// Construct this binding in the migration authority from its verified
/// inventories and admitted scope.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct MigrationBinding {
    tenant: String,
    project: String,
    source_digest: String,
    staged_digest: String,
}

impl MigrationBinding {
    /// Validates the migration identity's database representation.
    pub fn new(
        tenant: String,
        project: String,
        source_digest: String,
        staged_digest: String,
    ) -> Result<Self, StoreError> {
        if [&tenant, &project]
            .iter()
            .any(|value| value.is_empty() || value.contains('\0'))
            || [&source_digest, &staged_digest].iter().any(|digest| {
                digest.len() != 64
                    || !digest
                        .bytes()
                        .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
            })
        {
            return Err(unavailable("migration", "POSTGRES_BINDING"));
        }
        Ok(Self {
            tenant,
            project,
            source_digest,
            staged_digest,
        })
    }

    pub(crate) fn project(&self) -> &str {
        &self.project
    }

    pub(crate) fn tenant(&self) -> &str {
        &self.tenant
    }

    pub(crate) fn params<'a>(&'a self, epoch: &'a Option<i64>) -> [&'a (dyn ToSql + Sync); 5] {
        [
            &self.tenant,
            &self.project,
            &self.source_digest,
            &self.staged_digest,
            epoch,
        ]
    }
}

/// Durable admission state for an exact migration binding.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Admission {
    /// Current ownership epoch.
    pub epoch: i64,
    /// First epoch that admitted the target writer.
    pub admitted_epoch: Option<i64>,
}

/// Durable result of an exact ownership advance.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct FenceReceipt {
    /// Epoch supplied by the caller before the advance.
    pub predecessor_epoch: i64,
    /// Epoch durably assigned by that operation.
    pub successor_epoch: i64,
}

/// An exact receipt lookup and the current fence observed in the same snapshot.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct FenceDiscovery {
    /// Current admission and fence, independent of the receipt being present.
    pub admission: Admission,
    /// The retained receipt, if the exact operation committed.
    pub receipt: Option<FenceReceipt>,
}

/// PostgreSQL connection bound to one verified staging migration identity.
///
/// The connection uses a dedicated staging role. Construct a new connection
/// after an uncertain commit and perform discovery under current authority.
pub struct MigrationStore {
    client: Client,
    binding: MigrationBinding,
}

impl MigrationStore {
    /// Opens a TLS connection with hostname verification, an explicit trust
    /// root, and SCRAM channel binding required by the client.
    pub fn connect_tls(
        config: &Config,
        ca_pem: &[u8],
        binding: MigrationBinding,
    ) -> Result<Self, StoreError> {
        Ok(Self {
            client: connect(config, ca_pem)?,
            binding,
        })
    }

    /// Reads admission state. A missing row denotes a binding or fence conflict.
    /// A present row with no admitted epoch records durable absence.
    pub fn read_admission(&mut self, epoch: Option<i64>) -> Result<Option<Admission>, TxFailure> {
        const CATEGORY: &str = "transaction read_admission";
        let params = self.binding.params(&epoch);
        read_transaction(&mut self.client, CATEGORY, |tx| {
            tx.query_opt(
                "SELECT epoch, admitted_epoch FROM writ_migration.read_admission($1,$2,$3,$4,$5)",
                &params,
            )
            .and_then(|row| row.as_ref().map(parse_admission).transpose())
            .map_err(|error| driver_error(CATEGORY, &error))
        })
    }

    /// Records first admission after the migration authority authorizes this
    /// exact inventory and epoch. Exact retries retain the first admission.
    pub fn record_admission(&mut self, epoch: i64) -> Result<Option<Admission>, TxFailure> {
        const CATEGORY: &str = "transaction record_admission";
        let epoch = Some(epoch);
        let params = self.binding.params(&epoch);
        write_transaction(&mut self.client, CATEGORY, |tx| {
            tx.query_opt(
                "SELECT epoch, admitted_epoch FROM writ_migration.record_admission($1,$2,$3,$4,$5)",
                &params,
            )
            .and_then(|row| row.as_ref().map(parse_admission).transpose())
            .map(Finish::commit_if_present)
            .map_err(|error| driver_error(CATEGORY, &error))
        })
    }

    /// Advances the fence and durably binds the outcome to a stable operation
    /// UUID. A matching replay returns the original result.
    pub fn advance_fence(
        &mut self,
        predecessor: i64,
        operation_id: &str,
    ) -> Result<Option<FenceReceipt>, TxFailure> {
        const CATEGORY: &str = "transaction advance_fence";
        let predecessor = Some(predecessor);
        let [tenant, project, source, staged, epoch] = self.binding.params(&predecessor);
        write_transaction(&mut self.client, CATEGORY, |tx| {
            tx.query_opt(
                "SELECT predecessor_epoch, successor_epoch
                 FROM writ_migration.advance_fence_with_receipt($1,$2,$3,$4,$5,$6::text::uuid)",
                &[tenant, project, source, staged, epoch, &operation_id],
            )
            .and_then(|row| {
                row.map(|row| {
                    Ok(FenceReceipt {
                        predecessor_epoch: row.try_get("predecessor_epoch")?,
                        successor_epoch: row.try_get("successor_epoch")?,
                    })
                })
                .transpose()
            })
            .map(Finish::commit_if_present)
            .map_err(|error| driver_error(CATEGORY, &error))
        })
    }

    /// Discovers an exact operation UUID after a lost acknowledgement.
    /// A missing outer result denotes an inventory or current fence conflict.
    pub fn discover_fence(
        &mut self,
        current_epoch: Option<i64>,
        predecessor: i64,
        operation_id: &str,
    ) -> Result<Option<FenceDiscovery>, TxFailure> {
        const CATEGORY: &str = "transaction discover_fence";
        let [tenant, project, source, staged, epoch] = self.binding.params(&current_epoch);
        read_transaction(&mut self.client, CATEGORY, |tx| {
            tx.query_opt(
                "SELECT admission.epoch, admission.admitted_epoch,
                        receipt.predecessor_epoch, receipt.successor_epoch
                 FROM writ_migration.read_admission($1,$2,$3,$4,$5) AS admission
                 LEFT JOIN writ_migration.read_fence_receipt(
                     $1,$2,$3,$4,$6,$7::text::uuid
                 ) AS receipt ON true",
                &[
                    tenant,
                    project,
                    source,
                    staged,
                    epoch,
                    &predecessor,
                    &operation_id,
                ],
            )
            .map_err(|error| driver_error(CATEGORY, &error))?
            .map(|row| {
                let read = || {
                    Ok((
                        parse_admission(&row)?,
                        row.try_get::<_, Option<i64>>("predecessor_epoch")?,
                        row.try_get::<_, Option<i64>>("successor_epoch")?,
                    ))
                };
                let (admission, predecessor, successor) =
                    read().map_err(|error| driver_error(CATEGORY, &error))?;
                let receipt = match (predecessor, successor) {
                    (Some(predecessor_epoch), Some(successor_epoch)) => Some(FenceReceipt {
                        predecessor_epoch,
                        successor_epoch,
                    }),
                    (None, None) => None,
                    _ => return Err(unavailable(CATEGORY, "POSTGRES_INTEGRITY")),
                };
                Ok(FenceDiscovery { admission, receipt })
            })
            .transpose()
        })
    }
}

pub(crate) fn parse_admission(row: &Row) -> Result<Admission, postgres::Error> {
    Ok(Admission {
        epoch: row.try_get("epoch")?,
        admitted_epoch: row.try_get("admitted_epoch")?,
    })
}
