//! Payload-free Neo4j topology and authority-checked advisory reads.

mod graph;
#[cfg(feature = "sqlite-authority")]
mod sqlite_authority;
mod transport;

pub use graph::*;
pub use rustls::RootCertStore;
#[cfg(feature = "sqlite-authority")]
pub use sqlite_authority::{
    SqliteAuthority, SqliteAuthorityWriter, SqliteCleanupPlan, SqliteOperationReceipt,
    SqliteRestoreCheckpoint,
};
/// Detached authoritative view with payloads owned by the pinned read.
#[cfg(feature = "sqlite-authority")]
pub type SqliteAuthorityView = sqlite_authority::SqliteAuthorityView<'static>;
pub use transport::QueryApi;

/// Failure to validate or complete a graph operation.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum GraphError {
    /// Invalid request or response binding.
    Contract,
    /// Backend outage, stale projection or checkpoint mismatch.
    Unavailable,
    /// The session has no current admission for the requested scope.
    Unauthorized,
}

impl std::fmt::Display for GraphError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(match self {
            Self::Contract => "invalid Recall graph binding",
            Self::Unavailable => "Recall graph unavailable",
            Self::Unauthorized => "Recall graph access denied",
        })
    }
}

impl std::error::Error for GraphError {}
