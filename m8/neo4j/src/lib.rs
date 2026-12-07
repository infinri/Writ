//! Payload-free Neo4j topology and authority-checked advisory reads.

mod graph;
mod transport;

pub use graph::*;
pub use rustls::RootCertStore;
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
