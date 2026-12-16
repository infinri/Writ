//! Enterprise PostgreSQL storage for Writ.

pub(crate) use writ_broker::writ_kernel;
// Share M5b's exact chain encoding and replay rules with the M10 owner, as
// the existing host-contract boundary does. No SQLite dependency is needed.
mod accounting;
mod ledger;
mod migration;
#[path = "../../../persistence/sqlite/src/delegation/mod.rs"]
pub mod session_chain;
mod sink;
mod sink_adapter;

pub use sink::DispatchBridge;
pub use sink_adapter::PostgresEffectAdapter;

pub use accounting::{AccountedTakeover, TakeoverDiscovery, TakeoverStore};
pub use ledger::enterprise;
pub use ledger::{
    CurrentSession, ExecutionReceipt, M4PostgresAuthority, PostgresLedger, PostgresPromotionKeys,
    PostgresSessionIssuer, PostgresWorker, SessionReviewSource, SessionSignatures, SessionSource,
    SignoffWitness,
};

pub use migration::{Admission, FenceDiscovery, FenceReceipt, MigrationBinding, MigrationStore};

use std::sync::{Mutex, MutexGuard};
use std::time::Duration;

use native_tls::{Certificate, Protocol, TlsConnector};
use postgres::config::{ChannelBinding, Host, SslMode, TargetSessionAttrs};
use postgres::{Client, Config, IsolationLevel, Transaction};
use postgres_native_tls::MakeTlsConnector;
use writ_broker::store::{StoreError, TxFailure, TxStage};

fn unavailable(category: &str, code: &str) -> StoreError {
    StoreError::Unavailable {
        category: category.into(),
        code: code.into(),
    }
}

fn driver_error(category: &str, error: &postgres::Error) -> StoreError {
    let code = error.code().map_or("POSTGRES_DRIVER", |code| code.code());
    unavailable(category, code)
}

fn connect(config: &Config, ca_pem: &[u8]) -> Result<Client, StoreError> {
    // Explicit TCP hostname, role and database prevent libpq-style implicit
    // fallbacks. The deployment's trust root is the only accepted CA.
    if !matches!(config.get_hosts(), [Host::Tcp(host)] if !host.is_empty() && !host.contains('/'))
        || !config.get_hostaddrs().is_empty()
        || config.get_user().is_none_or(str::is_empty)
        || config.get_dbname().is_none_or(str::is_empty)
        || config.get_options().is_some()
    {
        return Err(unavailable("open", "POSTGRES_CONFIG"));
    }
    let ca = Certificate::from_pem(ca_pem).map_err(|_| unavailable("open", "POSTGRES_CA"))?;
    let connector = TlsConnector::builder()
        .disable_built_in_roots(true)
        .add_root_certificate(ca)
        .min_protocol_version(Some(Protocol::Tlsv12))
        .build()
        .map_err(|_| unavailable("open", "POSTGRES_TLS"))?;
    let mut config = config.clone();
    config
        .ssl_mode(SslMode::Require)
        .channel_binding(ChannelBinding::Require)
        .target_session_attrs(TargetSessionAttrs::ReadWrite)
        .connect_timeout(Duration::from_secs(5))
        .options(
            "-c search_path=pg_catalog -c synchronous_commit=on -c statement_timeout=10000 \
             -c lock_timeout=3000 -c idle_in_transaction_session_timeout=10000",
        );
    config
        .connect(MakeTlsConnector::new(connector))
        .map_err(|error| driver_error("open", &error))
}

/// A dedicated runtime login. Reconnect only between operations. Never rerun
/// a transaction body or turn a lost commit acknowledgement into a retry.
struct RuntimeConnection {
    client: Mutex<Client>,
    config: Config,
    ca: Vec<u8>,
}

impl RuntimeConnection {
    fn open(config: &Config, ca: &[u8]) -> Result<Self, StoreError> {
        Ok(Self {
            client: Mutex::new(connect(config, ca)?),
            config: config.clone(),
            ca: ca.to_vec(),
        })
    }

    fn session(&self, category: &str) -> Result<MutexGuard<'_, Client>, StoreError> {
        let mut client = self
            .client
            .lock()
            .map_err(|_| unavailable(category, "POSTGRES_LOCK"))?;
        if client.is_closed() {
            *client = connect(&self.config, &self.ca)?;
        }
        Ok(client)
    }

    fn begin_session(&self, category: &str) -> Result<MutexGuard<'_, Client>, TxFailure> {
        self.session(category)
            .map_err(|error| TxFailure::new(TxStage::Begin, error))
    }
}

enum Finish<T> {
    Commit(T),
    Rollback(T),
}

impl<T> Finish<Option<T>> {
    fn commit_if_present(value: Option<T>) -> Self {
        match value {
            Some(_) => Self::Commit(value),
            None => Self::Rollback(None),
        }
    }
}

fn read_transaction<T>(
    client: &mut Client,
    category: &str,
    operation: impl FnOnce(&mut Transaction<'_>) -> Result<T, StoreError>,
) -> Result<T, TxFailure> {
    transaction(client, category, true, |tx| {
        operation(tx).map(Finish::Rollback)
    })
}

fn write_transaction<T>(
    client: &mut Client,
    category: &str,
    operation: impl FnOnce(&mut Transaction<'_>) -> Result<Finish<T>, StoreError>,
) -> Result<T, TxFailure> {
    transaction(client, category, false, operation)
}

fn transaction<T>(
    client: &mut Client,
    category: &str,
    read_only: bool,
    operation: impl FnOnce(&mut Transaction<'_>) -> Result<Finish<T>, StoreError>,
) -> Result<T, TxFailure> {
    let mut tx = client
        .build_transaction()
        .isolation_level(IsolationLevel::ReadCommitted)
        .read_only(read_only)
        .start()
        .map_err(|error| TxFailure::new(TxStage::Begin, driver_error(category, &error)))?;
    let uncommitted = match operation(&mut tx) {
        Ok(Finish::Commit(value)) => {
            tx.commit()
                .map_err(|error| TxFailure::commit_unknown(driver_error(category, &error)))?;
            return Ok(value);
        }
        Ok(Finish::Rollback(value)) => Ok(value),
        Err(error) => Err(TxFailure::new(TxStage::Body, error)),
    };
    tx.rollback()
        .map_err(|error| TxFailure::new(TxStage::Commit, driver_error(category, &error)))?;
    uncommitted
}
