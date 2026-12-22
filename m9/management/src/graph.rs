//! Scoped, metadata-only management reads against the selected Neo4j GraphPort.
use crate::recall::{map, now};
use std::{path::Path, time::Duration};
use writ_kernel::json::{self, Value};
use writ_neo4j::{
    Admission, Budget, GraphError, Limits, Neo4jGraphPort, QueryApi, ReadAuthorization,
    ReadRequest, RootCertStore, Scope as GraphScope, SqliteMetadataAuthority,
};
use writ_policy_management_lab::{
    memory::{MemoryGraph, Neighborhood},
    Error, PinnedPrincipal, Result, Scope,
};

/// The authority store and projection are selected by the service configuration.
pub struct GraphReader {
    scope: GraphScope,
    authority: SqliteMetadataAuthority,
    graph: Neo4jGraphPort,
}

impl GraphReader {
    pub fn tls(authority: &str, root_der: Vec<u8>, user: &str, password: &str) -> Result<QueryApi> {
        let mut roots = RootCertStore::empty();
        roots.add(root_der.into()).map_err(|_| Error::Unavailable)?;
        QueryApi::tls(authority, roots, user, password, Duration::from_secs(2)).map_err(map)
    }

    pub fn new(
        query: QueryApi,
        database: &Path,
        scope: &Scope,
        generation: String,
        max_state_bytes: usize,
    ) -> Result<Self> {
        let scope = GraphScope {
            tenant: scope.tenant.clone(),
            project: scope.project.clone(),
        };
        let authority =
            SqliteMetadataAuthority::new(database, scope.clone(), generation, max_state_bytes)
                .map_err(map)?;
        // This is the existing GraphPort's whole-projection ceiling. The
        // management walk has its own smaller node and edge budgets.
        let graph = Neo4jGraphPort::new(
            query,
            Limits {
                nodes: 100_000,
                edges: 100_000,
            },
        )
        .map_err(map)?;
        Ok(Self {
            scope,
            authority,
            graph,
        })
    }
}

struct Viewer<'a> {
    guard: &'a dyn PinnedPrincipal,
    scope: &'a GraphScope,
    session: String,
    revision: i64,
    at: i64,
}

impl ReadAuthorization for Viewer<'_> {
    fn admit(
        &self,
        session_id: &str,
        scope: &GraphScope,
    ) -> std::result::Result<Option<Admission>, GraphError> {
        if session_id != self.session || scope != self.scope || !self.guard.still_valid() {
            return Ok(None);
        }
        Ok(Some(Admission {
            session_id: self.session.clone(),
            scope: scope.clone(),
            revision: self.revision,
            observed_at: self.at,
        }))
    }

    fn confirm(&self, admission: &Admission) -> std::result::Result<bool, GraphError> {
        Ok(admission.session_id == self.session
            && admission.revision == self.revision
            && &admission.scope == self.scope
            && admission.observed_at == self.at
            && self.guard.still_valid())
    }
}

impl MemoryGraph for GraphReader {
    fn neighborhood(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        query: Neighborhood,
    ) -> Result<Value> {
        if self.scope.tenant != scope.tenant || self.scope.project != scope.project {
            return Err(Error::NotFound);
        }
        if !(1..=200).contains(&query.nodes) || query.depth > 200 {
            return Err(Error::InvalidRequest);
        }
        let (session, revision) = guard.session_binding().ok_or(Error::Unauthorized)?;
        let viewer = Viewer {
            guard,
            scope: &self.scope,
            session,
            revision,
            at: now(guard).map_err(map)?,
        };
        let request = ReadRequest {
            scope: &self.scope,
            origin: &query.origin,
            budget: Budget {
                depth: query.depth,
                nodes: query.nodes,
                edges: 400,
            },
        };
        let runtime = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .map_err(|_| Error::Unavailable)?;
        let walk = runtime
            .block_on(
                self.graph
                    .read(&viewer, &self.authority, &viewer.session, &request),
            )
            .map_err(map)?;
        let earliest_end = walk
            .memories
            .iter()
            .map(|memory| memory.head.visible_until)
            .min();
        let nodes: Vec<_> = walk
            .memories
            .into_iter()
            .map(|memory| memory.value)
            .collect();
        let report = serde_json::json!({
            "contract":"writ-recall-neighborhood/1", "advisory":true,
            "scope":self.scope, "store_id":walk.checkpoint.binding.store_id,
            "revision":walk.checkpoint.binding.revision, "projection_digest":walk.checkpoint.digest,
            "depth":query.depth, "nodes":nodes, "edges":walk.edges, "truncated":walk.truncated
        });
        let result = json::parse(report.to_string().as_bytes()).map_err(|_| Error::Unavailable)?;
        let end = now(guard).map_err(map)?;
        if end < viewer.at || earliest_end.is_some_and(|expires| end >= expires) {
            return Err(Error::Unavailable);
        }
        Ok(result)
    }
}
