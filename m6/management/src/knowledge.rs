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

/// A full metadata revision. The owning service verifies the admitted source,
/// current grant, expected revision and replay key before committing.
pub struct MetadataEdit {
    pub source: String,
    pub expected_revision: i64,
    pub policy_digest: String,
    pub metadata: Value,
    pub key: String,
    pub preview: bool,
}

pub enum MetadataRequest {
    Inspect(String),
    Edit(MetadataEdit),
}

pub struct SourceRequest {
    pub operation: String,
    pub fields: writ_kernel::json::Map,
    pub preview: bool,
}

pub type ImportRequest = SourceRequest;

pub trait LifecycleBoundary {
    fn execute(
        &self,
        scope: &Scope,
        guard: &dyn crate::PinnedPrincipal,
        request: SourceRequest,
    ) -> Result<Value>;
}

pub trait HealthBoundary {
    fn execute(
        &self,
        scope: &Scope,
        guard: &dyn crate::PinnedPrincipal,
        request: SourceRequest,
    ) -> Result<Value>;
}

pub trait ImportBoundary {
    fn execute(
        &self,
        scope: &Scope,
        guard: &dyn crate::PinnedPrincipal,
        request: ImportRequest,
    ) -> Result<Value>;
}

pub trait MetadataBoundary {
    fn execute(
        &self,
        scope: &Scope,
        guard: &dyn crate::PinnedPrincipal,
        request: MetadataRequest,
    ) -> Result<Value>;
}

pub struct ProvenancePage {
    pub digest: String,
    pub limit: usize,
    pub offset: usize,
    pub selection: Option<String>,
}

pub trait KnowledgeBoundary {
    fn doctrine_edges(
        &self,
        _scope: &Scope,
        _job: &str,
        _node: &str,
        _limit: usize,
    ) -> Result<Value> {
        Err(Error::Unavailable)
    }

    fn search_sources(&self, _scope: &Scope, _term: &str, _limit: usize) -> Result<Vec<Value>> {
        Err(Error::Unavailable)
    }
    fn provenance(&self, _scope: &Scope, _page: ProvenancePage) -> Result<Value> {
        Err(Error::Unavailable)
    }

    fn inspect_candidates(&self, scope: &Scope, query: &str, page: Browse) -> Result<Value> {
        if page.cursor.is_none() && page.limit == 50 {
            return self.read(scope, query, true);
        }
        Err(Error::Unavailable)
    }

    fn browse(&self, _scope: &Scope, _request: Browse) -> Result<Value> {
        Err(Error::Unavailable)
    }

    fn read(&self, scope: &Scope, query: &str, inspect: bool) -> Result<Value>;
}
