//! Host-selected advisory knowledge reader.
use crate::{Error, Result, Scope};
use writ_kernel::json::Value;

/// Digest cursor and exact selection fingerprint from the previous page.
pub struct BrowseCursor {
    pub after: String,
    pub selection: String,
}
pub struct Browse {
    pub limit: usize,
    pub cursor: Option<BrowseCursor>,
}

pub trait KnowledgeBoundary {
    fn browse(&self, _scope: &Scope, _request: Browse) -> Result<Value> {
        Err(Error::Unavailable)
    }

    fn read(&self, scope: &Scope, query: &str, inspect: bool) -> Result<Value>;
}
