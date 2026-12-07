//! Enterprise PostgreSQL storage for Writ.

mod ledger;
mod migration;

pub use ledger::PostgresLedger;

pub use migration::{Admission, FenceDiscovery, FenceReceipt, MigrationBinding, MigrationStore};

use std::time::Duration;

use native_tls::{Certificate, Protocol, TlsConnector};
use postgres::config::{ChannelBinding, Host, SslMode};
use postgres::{Client, Config, Transaction};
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
        .connect_timeout(Duration::from_secs(5))
        .options(
            "-c search_path=pg_catalog -c synchronous_commit=on -c statement_timeout=10000 \
             -c lock_timeout=3000 -c idle_in_transaction_session_timeout=10000",
        );
    config
        .connect(MakeTlsConnector::new(connector))
        .map_err(|error| driver_error("open", &error))
}

fn transaction<T>(
    client: &mut Client,
    category: &str,
    read_only: bool,
    operation: impl FnOnce(&mut Transaction<'_>) -> Result<T, StoreError>,
) -> Result<T, TxFailure> {
    let mut tx = client
        .build_transaction()
        .read_only(read_only)
        .start()
        .map_err(|error| TxFailure::new(TxStage::Begin, driver_error(category, &error)))?;
    match operation(&mut tx) {
        Ok(value) => {
            tx.commit()
                .map_err(|error| TxFailure::commit_unknown(driver_error(category, &error)))?;
            Ok(value)
        }
        Err(error) => {
            tx.rollback().map_err(|rollback_error| {
                TxFailure::new(TxStage::Commit, driver_error(category, &rollback_error))
            })?;
            Err(TxFailure::new(TxStage::Body, error))
        }
    }
}
