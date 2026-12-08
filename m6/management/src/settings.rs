//! Installation-local operational settings, independently authorized by a pinned human grant.
use crate::{PinnedPrincipal, Result, Scope};
use writ_kernel::json::Value;

pub struct LoggingRequest {
    pub installation: String,
    pub component: String,
    pub change: Option<LoggingChange>,
}

pub struct LoggingChange {
    pub level: String,
    pub sink: String,
    pub expected_revision: i64,
    pub confirmation: Option<(String, String)>,
}

pub trait LoggingBoundary {
    fn execute(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        request: LoggingRequest,
    ) -> Result<Value>;
}
