//! Host-selected advisory knowledge reader.
use crate::{Result, Scope};
use writ_kernel::json::Value;

pub trait KnowledgeBoundary {
    fn read(&self, scope: &Scope, query: &str, inspect: bool) -> Result<Value>;
}
