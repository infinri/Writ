//! Payload-free Neo4j topology and authority-checked advisory reads.

mod graph;
#[cfg(feature = "sqlite-authority")]
mod sqlite_authority;
mod transport;

pub use graph::*;
pub use rustls::RootCertStore;
/// Detached authoritative view with payloads owned by the pinned read.
#[cfg(feature = "sqlite-authority")]
pub use sqlite_authority::SqliteAuthorityView;
#[cfg(feature = "sqlite-authority")]
pub use sqlite_authority::{
    ConsentedMemory, CorrectionEvidence, CorrectionRequest, HeadBinding, RemovalRequest,
    RemovalStep, SqliteAuthority, SqliteAuthorityWriter, SqliteCleanupPlan,
    SqliteMetadataAuthority, SqliteOperationReceipt, SqliteRestoreCheckpoint, VisibilityRequest,
};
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
    /// A steward mutation named an obsolete authority or head revision.
    RevisionConflict,
    /// A steward request reused an operation identifier with a different binding.
    IdempotencyConflict,
}

impl std::fmt::Display for GraphError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(match self {
            Self::Contract => "invalid Recall graph binding",
            Self::Unavailable => "Recall graph unavailable",
            Self::Unauthorized => "Recall graph access denied",
            Self::RevisionConflict => "Recall revision conflict",
            Self::IdempotencyConflict => "Recall operation conflicts with its durable receipt",
        })
    }
}

impl std::error::Error for GraphError {}
