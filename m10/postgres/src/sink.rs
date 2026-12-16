//! Forward exact committed coordinator dispatches to a separately admitted transactional sink.
use crate::{
    driver_error, read_transaction, unavailable, write_transaction, Finish, MigrationBinding,
    RuntimeConnection,
};
use postgres::Config;
use writ_broker::store::{StoreError, TxFailure};

/// One independently configured bridge. Each connection authenticates its own server and scoped login.
/// Deployment assigns the target and credentials; workers cannot supply them per request.
pub struct DispatchBridge {
    coordinator: RuntimeConnection,
    sink: RuntimeConnection,
    binding: MigrationBinding,
    sink_identity: String,
}

impl DispatchBridge {
    /// Open both fixed TLS/SCRAM connections and bind the logical sink identity.
    pub fn connect_tls(
        coordinator: &Config,
        coordinator_ca: &[u8],
        sink: &Config,
        sink_ca: &[u8],
        binding: MigrationBinding,
        sink_identity: String,
    ) -> Result<Self, StoreError> {
        if sink_identity.is_empty() {
            return Err(unavailable("open", "POSTGRES_SINK_IDENTITY"));
        }
        Ok(Self {
            coordinator: RuntimeConnection::open(coordinator, coordinator_ca)?,
            sink: RuntimeConnection::open(sink, sink_ca)?,
            binding,
            sink_identity,
        })
    }

    /// Read the permit number from the committed dispatch at its original epoch and forward it.
    /// No caller-supplied number or outcome is accepted. A retry after unknown delivery is idempotent.
    pub fn register_dispatch(
        &mut self,
        epoch: i64,
        key: &str,
        fingerprint: &str,
    ) -> Result<bool, TxFailure> {
        let epoch = Some(epoch);
        let [t, p, s, g, e] = self.binding.params(&epoch);
        let identity = &self.sink_identity;
        let read = "transaction discover_sink_dispatch";
        let number = read_transaction(&mut *self.coordinator.begin_session(read)?, read, |tx| {
            tx.query_one(
                "SELECT writ_ledger.dispatch_for_sink($1,$2,$3,$4,$5,$6,$7,$8)",
                &[t, p, s, g, e, &key, &fingerprint, &identity],
            )
            .and_then(|row| row.try_get::<_, Option<i64>>(0))
            .map_err(|error| driver_error(read, &error))
        })?;
        let Some(number) = number else {
            return Ok(false);
        };
        let write = "transaction register_sink_dispatch";
        write_transaction(&mut *self.sink.begin_session(write)?, write, |tx| {
            let accepted = tx
                .query_one(
                    "SELECT writ_effect_sink.register_bound_dispatch($1,$2,$3,$4,$5,$6,$7,$8,$9)",
                    &[t, p, s, g, e, &number, &key, &fingerprint, &identity],
                )
                .and_then(|row| row.try_get::<_, bool>(0))
                .map_err(|error| driver_error(write, &error))?;
            Ok(if accepted {
                Finish::Commit(true)
            } else {
                Finish::Rollback(false)
            })
        })
    }
}
