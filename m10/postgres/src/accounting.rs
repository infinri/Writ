use postgres::{Client, Config, Row, Statement};
use writ_broker::store::{StoreError, TxFailure};

use crate::{
    connect, driver_error, read_transaction, unavailable, write_transaction, Admission,
    FenceReceipt, Finish, MigrationBinding,
};

/// Durable accounting recorded atomically with an exact fence advance.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct AccountedTakeover {
    /// Original predecessor and committed successor.
    pub fence: FenceReceipt,
    /// Tenant's outstanding reservations, dispatched and unresolved effects.
    pub outstanding: i64,
    /// Tenant's enforced quota at the time of takeover.
    pub quota_limit: i64,
    /// First unallocated permit at the time of takeover.
    pub next_permit: i64,
}

/// Exact accounted takeover discovery under the currently observed fence.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct TakeoverDiscovery {
    /// Current admission and ownership state.
    pub admission: Admission,
    /// Original transaction's accounting, when it committed.
    pub takeover: Option<AccountedTakeover>,
}

/// Scoped, TLS-authenticated connection for governed enterprise fence advances.
pub struct TakeoverStore {
    client: Client,
    binding: MigrationBinding,
    advance_statement: Statement,
    discover_statement: Statement,
}

impl TakeoverStore {
    /// Opens a connection authenticated with the configured CA, hostname and SCRAM.
    pub fn connect_tls(
        config: &Config,
        ca_pem: &[u8],
        binding: MigrationBinding,
    ) -> Result<Self, StoreError> {
        let mut client = connect(config, ca_pem)?;
        let advance_statement = client
            .prepare(
                "SELECT * FROM writ_ledger.advance_accounted_fence($1,$2,$3,$4,$5,$6::text::uuid)",
            )
            .map_err(|error| driver_error("open", &error))?;
        let discover_statement = client
            .prepare(
                "SELECT * FROM writ_ledger.read_accounted_fence($1,$2,$3,$4,$5,$6,$7::text::uuid)",
            )
            .map_err(|error| driver_error("open", &error))?;
        Ok(Self {
            client,
            binding,
            advance_statement,
            discover_statement,
        })
    }

    /// Verifies tenant accounting, advances the fence and records both results.
    /// An exact UUID replay returns the original result, including original quota totals.
    pub fn advance(
        &mut self,
        predecessor: i64,
        operation_id: &str,
    ) -> Result<Option<AccountedTakeover>, TxFailure> {
        const CATEGORY: &str = "transaction advance_accounted_fence";
        let predecessor = Some(predecessor);
        let [tenant, project, source, staged, epoch] = self.binding.params(&predecessor);
        write_transaction(&mut self.client, CATEGORY, |tx| {
            let row = tx
                .query_opt(
                    &self.advance_statement,
                    &[tenant, project, source, staged, epoch, &operation_id],
                )
                .map_err(|error| driver_error(CATEGORY, &error))?;
            let takeover = row
                .as_ref()
                .map(|row| parse_takeover(CATEGORY, row))
                .transpose()?;
            if matches!(takeover, Some(None)) {
                return Err(unavailable(CATEGORY, "POSTGRES_INTEGRITY"));
            }
            Ok(Finish::commit_if_present(takeover.flatten()))
        })
    }

    /// Reads the current fence and the result of the exact operation UUID together.
    pub fn discover(
        &mut self,
        current_epoch: Option<i64>,
        predecessor: i64,
        operation_id: &str,
    ) -> Result<Option<TakeoverDiscovery>, TxFailure> {
        const CATEGORY: &str = "transaction read_accounted_fence";
        let [tenant, project, source, staged, epoch] = self.binding.params(&current_epoch);
        read_transaction(&mut self.client, CATEGORY, |tx| {
            tx.query_opt(
                &self.discover_statement,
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
                Ok(TakeoverDiscovery {
                    admission: crate::migration::parse_admission(&row)
                        .map_err(|error| driver_error(CATEGORY, &error))?,
                    takeover: parse_takeover(CATEGORY, &row)?,
                })
            })
            .transpose()
        })
    }
}

fn parse_takeover(category: &str, row: &Row) -> Result<Option<AccountedTakeover>, StoreError> {
    let fields = || {
        Ok::<_, postgres::Error>((
            row.try_get("predecessor_epoch")?,
            row.try_get("successor_epoch")?,
            row.try_get("outstanding")?,
            row.try_get("quota_limit")?,
            row.try_get("next_permit")?,
        ))
    };
    match fields().map_err(|error| driver_error(category, &error))? {
        (None, None, None, None, None) => Ok(None),
        (
            Some(predecessor_epoch),
            Some(successor_epoch),
            Some(outstanding),
            Some(quota_limit),
            Some(next_permit),
        ) => Ok(Some(AccountedTakeover {
            fence: FenceReceipt {
                predecessor_epoch,
                successor_epoch,
            },
            outstanding,
            quota_limit,
            next_permit,
        })),
        _ => Err(unavailable(category, "POSTGRES_INTEGRITY")),
    }
}
