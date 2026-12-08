use std::collections::{HashMap, HashSet, VecDeque};
use std::fmt::Write;
use std::io::{self, BufWriter};
use std::time::Duration;

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};

use crate::{GraphError, QueryApi};

/// Tenant and project combination scoped to one Recall projection.
#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Scope {
    /// Tenant identifier.
    pub tenant: String,
    /// Project identifier within the tenant.
    pub project: String,
}

impl Scope {
    pub(crate) fn valid(&self) -> bool {
        [&self.tenant, &self.project].into_iter().all(|value| {
            let mut bytes = value.bytes();
            value.len() <= 64
                && bytes
                    .next()
                    .is_some_and(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit())
                && bytes.all(|byte| {
                    byte.is_ascii_lowercase()
                        || byte.is_ascii_digit()
                        || matches!(byte, b'_' | b'-')
                })
        })
    }
}

/// Scope, authority store generation and revision from one transaction.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Binding {
    /// Exact tenant and project.
    pub scope: Scope,
    /// Authoritative store generation, changed after a restore.
    pub store_id: String,
    /// Authoritative view revision.
    pub revision: i64,
}

/// Payload-free current memory identifier and visibility interval.
#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Node {
    /// Revision lineage identifier.
    pub memory_id: String,
    /// Current revision.
    pub revision: i64,
    /// Earliest observable time, inclusive.
    pub visible_from: i64,
    /// Consent or retention end, exclusive.
    pub visible_until: i64,
}

impl Node {
    pub(crate) fn visible(&self, at: i64) -> bool {
        self.visible_from <= at && at < self.visible_until
    }
}

/// Approved Recall graph relation.
#[derive(Clone, Copy, Debug, Deserialize, Eq, Hash, Ord, PartialEq, PartialOrd, Serialize)]
#[serde(rename_all = "kebab-case")]
pub enum Relation {
    /// Contradicts the target.
    Contradicts,
    /// Derived from the target.
    DerivedFrom,
    /// Related to the target.
    RelatedTo,
    /// Supports the target.
    Supports,
}

/// Exact revisions and catalog provenance of a directed projection edge.
#[derive(Clone, Debug, Deserialize, Eq, Hash, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Edge {
    /// Canonical `sha256:<hex>` catalog evidence digest.
    pub evidence_sha256: String,
    /// Earliest time at which the edge can be used.
    pub observed_at: i64,
    /// Origin identifier within the enclosing scope.
    pub origin: String,
    /// Origin revision.
    pub origin_revision: i64,
    /// Directed edge type.
    pub relation: Relation,
    /// Catalog source identifier.
    pub source_id: String,
    /// Target identifier within the enclosing scope.
    pub target: String,
    /// Target revision.
    pub target_revision: i64,
}

impl Edge {
    pub(crate) fn traversal_order(&self) -> (&str, i64, &str, i64, Relation, &str, &str, i64) {
        (
            &self.origin,
            self.origin_revision,
            &self.target,
            self.target_revision,
            self.relation,
            &self.source_id,
            &self.evidence_sha256,
            self.observed_at,
        )
    }
}

/// Complete payload-free export from a scoped authority snapshot.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Snapshot {
    /// Exact scoped export binding.
    pub binding: Binding,
    /// Export observation time.
    pub observed_at: i64,
    /// Exported current memory heads.
    pub nodes: Vec<Node>,
    /// Exported exact revision-bound edges.
    pub edges: Vec<Edge>,
}

// Keep serialized field names lexicographic for the version-one digest.
#[derive(Serialize)]
struct SnapshotJson<'a> {
    edges: &'a [Edge],
    nodes: &'a [Node],
    observed_at: i64,
    project: &'a str,
    revision: i64,
    store_id: &'a str,
    tenant: &'a str,
}

impl<'a> From<&'a Snapshot> for SnapshotJson<'a> {
    fn from(snapshot: &'a Snapshot) -> Self {
        Self {
            edges: &snapshot.edges,
            nodes: &snapshot.nodes,
            observed_at: snapshot.observed_at,
            project: &snapshot.binding.scope.project,
            revision: snapshot.binding.revision,
            store_id: &snapshot.binding.store_id,
            tenant: &snapshot.binding.scope.tenant,
        }
    }
}

#[derive(Serialize)]
struct Publication<'a> {
    #[serde(flatten)]
    snapshot: SnapshotJson<'a>,
    endpoints: Vec<(usize, usize)>,
    digest: &'a str,
    previous: Option<&'a str>,
    previous_revision: Option<i64>,
    previous_observed_at: Option<i64>,
    node_limit: usize,
    edge_limit: usize,
}

// Neo4j returns positional rows so property names are not sent for each item.
#[derive(Clone, Deserialize)]
struct RetainedNode(String, i64, i64, i64);

impl From<RetainedNode> for Node {
    fn from(RetainedNode(memory_id, revision, visible_from, visible_until): RetainedNode) -> Self {
        Self {
            memory_id,
            revision,
            visible_from,
            visible_until,
        }
    }
}

#[derive(Clone, Deserialize)]
struct RetainedEdge(String, i64, String, i64, Relation, String, String, i64);

impl From<RetainedEdge> for Edge {
    fn from(
        RetainedEdge(
            origin,
            origin_revision,
            target,
            target_revision,
            relation,
            source_id,
            evidence_sha256,
            observed_at,
        ): RetainedEdge,
    ) -> Self {
        Self {
            origin,
            origin_revision,
            target,
            target_revision,
            relation,
            source_id,
            evidence_sha256,
            observed_at,
        }
    }
}

type RetainedRow = (
    String,
    String,
    String,
    i64,
    i64,
    String,
    Vec<RetainedNode>,
    Vec<RetainedEdge>,
);

/// Scoped digest retained independently by a restore or replay coordinator.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Checkpoint {
    /// Export scope and authority view.
    pub binding: Binding,
    /// Export observation time.
    pub observed_at: i64,
    /// Canonical SHA-256 digest in lowercase hexadecimal.
    pub digest: String,
}

/// Maximum payload-free topology fetched or published by an adapter.
#[derive(Clone, Copy, Debug)]
pub struct Limits {
    /// Node ceiling, from 1 through 100,000.
    pub nodes: usize,
    /// Edge ceiling, from 1 through 100,000.
    pub edges: usize,
}

/// Per-read traversal limits.
#[derive(Clone, Copy, Debug)]
pub struct Budget {
    /// Maximum number of hops.
    pub depth: usize,
    /// Maximum number of returned nodes, including the origin.
    pub nodes: usize,
    /// Maximum number of candidates inspected after visibility checks.
    pub edges: usize,
}

/// Identity, visibility and payload returned by the authoritative snapshot.
pub struct Memory<T> {
    /// Exact scope of the visible memory.
    pub scope: Scope,
    /// Revision and authoritative visibility interval.
    pub head: Node,
    /// Authoritatively bound payload.
    pub value: T,
}

/// One read-consistent authority view with the scope and time already pinned.
pub trait AuthorityView {
    /// Memory payload type owned by the authority.
    type Payload;

    /// Scoped authority revision pinned by this view.
    fn binding(&self) -> &Binding;

    /// Trusted time at which visibility is evaluated.
    fn observed_at(&self) -> i64;

    /// Returns the current memory only after its content and consent are verified.
    fn visible_memory(&self, memory_id: &str) -> Result<Option<Memory<Self::Payload>>, GraphError>;

    /// Checks that both endpoints and the exact catalog provenance are authorized.
    fn contains_visible_edge(&self, edge: &Edge) -> Result<bool, GraphError>;
}

/// Factory for a transaction-pinned view after the Neo4j read completes.
pub trait AuthorityReadPort {
    /// Type holding the pinned authority transaction or its materialized snapshot.
    type View<'a>: AuthorityView
    where
        Self: 'a;

    /// Pins the authority scope, store generation, revision and time together.
    fn read_view(&self, scope: &Scope, at: i64) -> Result<Self::View<'_>, GraphError>;

    /// Executes a synchronous read while the authority snapshot is pinned.
    /// Streaming authorities can materialize just the payloads the walk visits.
    fn with_read_view<'a, T>(
        &'a self,
        scope: &Scope,
        at: i64,
        read: impl FnOnce(
            &dyn AuthorityView<Payload = <Self::View<'a> as AuthorityView>::Payload>,
        ) -> Result<T, GraphError>,
    ) -> Result<T, GraphError> {
        let view = self.read_view(scope, at)?;
        read(&view)
    }
}

/// Exact admission supplied by the service's session authority.
pub struct Admission {
    /// Authenticated service session identifier.
    pub session_id: String,
    /// Authorized tenant and project.
    pub scope: Scope,
    /// Session authorization revision.
    pub revision: i64,
    /// Trusted observation time for the admitted read.
    pub observed_at: i64,
}

/// Current scoped admission and final authorization confirmation.
pub trait ReadAuthorization {
    /// Admits the authenticated session to the exact scope and supplies trusted time.
    fn admit(&self, session_id: &str, scope: &Scope) -> Result<Option<Admission>, GraphError>;

    /// Confirms the admission is still current after the graph and authority reads.
    fn confirm(&self, admission: &Admission) -> Result<bool, GraphError>;
}

/// Authority-checked walk rooted at the requested memory.
pub struct Walk<T> {
    /// Exact checkpoint used for the read.
    pub checkpoint: Checkpoint,
    /// Ordered breadth-first traversal payloads.
    pub memories: Vec<Memory<T>>,
    /// Ordered, individually verified catalog evidence edges.
    pub edges: Vec<Edge>,
    /// An authorized candidate was omitted due to the node or edge budget.
    pub truncated: bool,
}

/// Neo4j implementation of the Recall projection and advisory read boundary.
pub struct Neo4jGraphPort {
    query: QueryApi,
    limits: Limits,
}

impl Neo4jGraphPort {
    /// Creates a port over a fixed authenticated Query API client.
    pub fn new(query: QueryApi, limits: Limits) -> Result<Self, GraphError> {
        if !(1..=100_000).contains(&limits.nodes) || !(1..=100_000).contains(&limits.edges) {
            return Err(GraphError::Contract);
        }
        Ok(Self { query, limits })
    }

    #[cfg(feature = "sqlite-authority")]
    pub(crate) fn limits(&self) -> Limits {
        self.limits
    }

    /// Applies the scoped constraint and memory lookup index using the migration account.
    pub async fn initialize_schema(&self) -> Result<(), GraphError> {
        for statement in [
            include_str!("scope_constraint.cypher"),
            include_str!("memory_index.cypher"),
            "CALL db.awaitIndex('writ_recall_memory_id', 30)",
        ] {
            // A simultaneous migration can hit a schema lock. The migration
            // statements are idempotent and safe to retry once.
            match self
                .query
                .statement::<Vec<Value>>(statement, json!({}))
                .await
            {
                Err(GraphError::Unavailable) => {
                    tokio::time::sleep(Duration::from_millis(100)).await;
                    self.query
                        .statement::<Vec<Value>>(statement, json!({}))
                        .await?;
                }
                result => {
                    result?;
                }
            }
        }
        let constraint: Vec<(String, String, Vec<String>, Vec<String>)> = self
            .query
            .statement(
                "SHOW CONSTRAINTS YIELD name, type, entityType, labelsOrTypes, properties
             WHERE name = 'writ_recall_scope'
             RETURN type, entityType, labelsOrTypes, properties",
                json!({}),
            )
            .await?;
        if !matches!(constraint.as_slice(),
            [(kind, entity, labels, properties)] if kind == "UNIQUENESS" && entity == "NODE"
                && labels == &["WritRecallScope"] && properties == &["tenant", "project"])
        {
            return Err(GraphError::Contract);
        }
        type IndexDescriptor = (String, String, Vec<String>, Vec<String>, String);
        let index: Vec<IndexDescriptor> = self
            .query
            .statement(
                "SHOW INDEXES YIELD name, type, entityType, labelsOrTypes, properties, state
             WHERE name = 'writ_recall_memory_id'
             RETURN type, entityType, labelsOrTypes, properties, state",
                json!({}),
            )
            .await?;
        match index.as_slice() {
            [(kind, entity, labels, properties, state)]
                if kind == "RANGE"
                    && entity == "NODE"
                    && labels == &["WritRecallNode"]
                    && properties == &["memory_id"]
                    && state == "ONLINE" =>
            {
                Ok(())
            }
            _ => Err(GraphError::Contract),
        }
    }

    /// Atomically replaces one scoped projection and reads back the retained topology.
    ///
    /// The previous checkpoint fences replacement. The published snapshot can
    /// be replayed after a lost response, with or without the original fence.
    /// Query API implicit commit can succeed before the client receives or
    /// verifies the result. Treat a transport or readback error as uncertain
    /// and confirm with the exact same snapshot or independently held checkpoint.
    pub async fn publish(
        &self,
        mut snapshot: Snapshot,
        previous: Option<&Checkpoint>,
    ) -> Result<Checkpoint, GraphError> {
        normalize(&mut snapshot, self.limits)?;
        let check = checkpoint(&snapshot)?;
        if let Some(prior) = previous {
            if prior.binding.scope != check.binding.scope
                || prior.binding.store_id != check.binding.store_id
                || prior.binding.revision < 0
                || prior.observed_at < 0
                || !digest_valid(&prior.digest)
            {
                return Err(GraphError::Contract);
            }
        }
        // Normalization sorted and validated both endpoints before these
        // ordinals are used to link the newly created scoped nodes.
        let endpoint = |id: &str| {
            snapshot
                .nodes
                .binary_search_by(|node| node.memory_id.as_str().cmp(id))
                .map_err(|_| GraphError::Contract)
        };
        let endpoints = snapshot
            .edges
            .iter()
            .map(|edge| Ok((endpoint(&edge.origin)?, endpoint(&edge.target)?)))
            .collect::<Result<_, GraphError>>()?;
        let rows = self
            .query
            .statement(
                concat!(
                    include_str!("publish.cypher"),
                    include_str!("retained.cypher")
                ),
                Publication {
                    snapshot: SnapshotJson::from(&snapshot),
                    endpoints,
                    digest: &check.digest,
                    previous: previous.map(|prior| prior.digest.as_str()),
                    previous_revision: previous.map(|prior| prior.binding.revision),
                    previous_observed_at: previous.map(|prior| prior.observed_at),
                    node_limit: self.limits.nodes + 1,
                    edge_limit: self.limits.edges + 1,
                },
            )
            .await?;
        let (_, retained) = retained(&check.binding.scope, rows, self.limits)?;
        if retained != check {
            return Err(GraphError::Unavailable);
        }
        Ok(retained)
    }

    /// Recomputes the live projection checkpoint at or before the specified time.
    pub async fn retained_checkpoint(
        &self,
        scope: &Scope,
        at: i64,
    ) -> Result<Checkpoint, GraphError> {
        let (_, checkpoint) = self.read_snapshot(scope, at).await?;
        Ok(checkpoint)
    }

    /// Validates the exact topology in a staged Neo4j store against an
    /// independently retained checkpoint before coordinated restore.
    pub async fn verify_restore_candidate(&self, expected: &Checkpoint) -> Result<(), GraphError> {
        let actual = self
            .retained_checkpoint(&expected.binding.scope, i64::MAX)
            .await?;
        if actual != *expected {
            return Err(GraphError::Unavailable);
        }
        Ok(())
    }

    /// Checks both staged stores against the coordinator's independent checkpoint.
    /// The caller supplies the complete payload-free export from a single verified
    /// authority restore transaction at the checkpoint's observation time.
    pub async fn verify_restore_with_authority(
        &self,
        expected: &Checkpoint,
        mut authority: Snapshot,
    ) -> Result<(), GraphError> {
        normalize(&mut authority, self.limits)?;
        if checkpoint(&authority)? != *expected {
            return Err(GraphError::Unavailable);
        }
        self.verify_restore_candidate(expected).await
    }

    async fn read_snapshot(
        &self,
        scope: &Scope,
        at: i64,
    ) -> Result<(Snapshot, Checkpoint), GraphError> {
        if !scope.valid() || at < 0 {
            return Err(GraphError::Contract);
        }
        let rows = self
            .query
            .statement(
                concat!(include_str!("read.cypher"), include_str!("retained.cypher")),
                json!({
                    "tenant": scope.tenant, "project": scope.project, "at": at,
                    "node_limit": self.limits.nodes + 1, "edge_limit": self.limits.edges + 1,
                }),
            )
            .await?;
        let result = retained(scope, rows, self.limits)?;
        if result.0.observed_at > at {
            return Err(GraphError::Contract);
        }
        Ok(result)
    }

    /// Reads scoped topology, opens a fresh authority view, checks exact
    /// provenance and confirms the same authorization before releasing content.
    pub async fn read<'a, A: AuthorityReadPort>(
        &self,
        authorization: &impl ReadAuthorization,
        authority: &'a A,
        session_id: &str,
        request: &ReadRequest<'_>,
    ) -> Result<Walk<<A::View<'a> as AuthorityView>::Payload>, GraphError> {
        let ReadRequest {
            scope,
            origin,
            budget,
        } = *request;
        if !identifier(session_id)
            || !scope.valid()
            || !identifier(origin)
            || budget.nodes == 0
            || budget.nodes > self.limits.nodes
            || budget.edges > self.limits.edges
            || budget.depth > self.limits.nodes
        {
            return Err(GraphError::Contract);
        }
        let admission = authorization
            .admit(session_id, scope)?
            .ok_or(GraphError::Unauthorized)?;
        if admission.session_id != session_id
            || admission.scope != *scope
            || admission.revision < 0
            || admission.observed_at < 0
        {
            return Err(GraphError::Unauthorized);
        }
        let at = admission.observed_at;
        let (snapshot, checkpoint) = self.read_snapshot(scope, at).await?;
        let result = authority.with_read_view(scope, at, |view| {
            if view.binding().scope != *scope || view.observed_at() != at {
                return Err(GraphError::Contract);
            }
            if view.binding() != &checkpoint.binding {
                return Err(GraphError::Unavailable);
            }
            walk(snapshot, checkpoint, view, origin, at, budget)
        })?;
        if !authorization.confirm(&admission)? {
            return Err(GraphError::Unauthorized);
        }
        Ok(result)
    }
}

/// Exact scope, root and traversal budget supplied by the caller.
pub struct ReadRequest<'a> {
    /// Requested tenant and project.
    pub scope: &'a Scope,
    /// Origin lineage identifier.
    pub origin: &'a str,
    /// Bounds on the breadth-first read.
    pub budget: Budget,
}

pub(crate) fn identifier(value: &str) -> bool {
    let mut bytes = value.bytes();
    value.len() <= 96
        && bytes.next().is_some_and(|byte| byte.is_ascii_lowercase())
        && bytes.all(|byte| {
            byte.is_ascii_lowercase() || byte.is_ascii_digit() || matches!(byte, b'.' | b'_' | b'-')
        })
}

pub(crate) fn source_id_valid(value: &str) -> bool {
    identifier(value)
        || value
            .strip_prefix("import/sha256:")
            .is_some_and(digest_valid)
}

pub(crate) fn digest_valid(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
}

fn normalize(snapshot: &mut Snapshot, limits: Limits) -> Result<(), GraphError> {
    if !snapshot.binding.scope.valid()
        || !identifier(&snapshot.binding.store_id)
        || snapshot.binding.revision < 0
        || snapshot.observed_at < 0
        || snapshot.nodes.len() > limits.nodes
        || snapshot.edges.len() > limits.edges
    {
        return Err(GraphError::Contract);
    }
    snapshot
        .nodes
        .sort_unstable_by(|a, b| a.memory_id.cmp(&b.memory_id));
    snapshot
        .edges
        .sort_unstable_by(|left, right| left.traversal_order().cmp(&right.traversal_order()));
    let mut nodes = HashMap::with_capacity(snapshot.nodes.len());
    for node in &snapshot.nodes {
        if !identifier(&node.memory_id)
            || node.revision <= 0
            || node.visible_from < 0
            || node.visible_until <= node.visible_from.max(snapshot.observed_at)
            || nodes.insert(node.memory_id.as_str(), node).is_some()
        {
            return Err(GraphError::Contract);
        }
    }
    if snapshot.edges.windows(2).any(|pair| pair[0] == pair[1]) {
        return Err(GraphError::Contract);
    }
    for edge in &snapshot.edges {
        let Some(source) = nodes.get(edge.origin.as_str()) else {
            return Err(GraphError::Contract);
        };
        let Some(target) = nodes.get(edge.target.as_str()) else {
            return Err(GraphError::Contract);
        };
        if edge.origin == edge.target
            || edge.origin_revision != source.revision
            || edge.target_revision != target.revision
            || !source_id_valid(&edge.source_id)
            || !edge
                .evidence_sha256
                .strip_prefix("sha256:")
                .is_some_and(digest_valid)
            || edge.observed_at < 0
            || source.visible_until.min(target.visible_until)
                <= snapshot
                    .observed_at
                    .max(edge.observed_at)
                    .max(source.visible_from)
                    .max(target.visible_from)
        {
            return Err(GraphError::Contract);
        }
    }
    Ok(())
}

fn checkpoint(snapshot: &Snapshot) -> Result<Checkpoint, GraphError> {
    struct DigestWriter(Sha256);

    impl io::Write for DigestWriter {
        fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
            self.0.update(bytes);
            Ok(bytes.len())
        }

        fn flush(&mut self) -> io::Result<()> {
            Ok(())
        }
    }

    let mut sha = Sha256::new();
    sha.update(b"writ-neo4j-recall-projection/1\0");
    let mut writer = BufWriter::new(DigestWriter(sha));
    serde_json::to_writer(&mut writer, &SnapshotJson::from(snapshot))
        .map_err(|_| GraphError::Contract)?;
    let sha = writer.into_inner().map_err(|_| GraphError::Contract)?.0;
    let mut digest = String::with_capacity(64);
    for byte in sha.finalize() {
        write!(digest, "{byte:02x}").map_err(|_| GraphError::Contract)?;
    }
    Ok(Checkpoint {
        binding: snapshot.binding.clone(),
        observed_at: snapshot.observed_at,
        digest,
    })
}

fn retained(
    scope: &Scope,
    rows: Vec<RetainedRow>,
    limits: Limits,
) -> Result<(Snapshot, Checkpoint), GraphError> {
    if rows.is_empty() {
        return Err(GraphError::Unavailable);
    }
    if rows.len() != 1 {
        return Err(GraphError::Contract);
    }
    let (tenant, project, store_id, revision, observed_at, digest, nodes, edges) =
        rows.into_iter().next().ok_or(GraphError::Contract)?;
    if tenant != scope.tenant || project != scope.project {
        return Err(GraphError::Contract);
    }
    if nodes.len() > limits.nodes || edges.len() > limits.edges {
        return Err(GraphError::Unavailable);
    }
    let mut snapshot = Snapshot {
        binding: Binding {
            scope: Scope { tenant, project },
            store_id,
            revision,
        },
        observed_at,
        nodes: nodes.into_iter().map(Node::from).collect(),
        edges: edges.into_iter().map(Edge::from).collect(),
    };
    normalize(&mut snapshot, limits)?;
    let check = checkpoint(&snapshot)?;
    if check.digest != digest {
        return Err(GraphError::Unavailable);
    }
    Ok((snapshot, check))
}

fn walk<V: AuthorityView + ?Sized>(
    snapshot: Snapshot,
    checkpoint: Checkpoint,
    view: &V,
    origin: &str,
    at: i64,
    budget: Budget,
) -> Result<Walk<V::Payload>, GraphError> {
    // Retained topology is already sorted by identifier and edge origin.
    // Seek only the nodes and outgoing edge ranges reached by this walk.
    let visible_node = |id: &str| {
        snapshot
            .nodes
            .binary_search_by(|node| node.memory_id.as_str().cmp(id))
            .ok()
            .map(|index| &snapshot.nodes[index])
            .filter(|node| node.visible(at))
    };
    let mut result = Walk {
        checkpoint,
        memories: Vec::new(),
        edges: Vec::new(),
        truncated: false,
    };
    let first = view.visible_memory(origin)?;
    let Some(first) = checked_memory(
        first,
        visible_node(origin),
        &result.checkpoint.binding.scope,
    )?
    else {
        return Ok(result);
    };
    result.memories.push(first);

    let mut seen = HashSet::from([origin]);
    let mut queue = VecDeque::from([(origin, 0)]);
    let mut inspected = 0;
    while let Some((source, depth)) = queue.pop_front() {
        if depth == budget.depth {
            continue;
        }
        let start = snapshot
            .edges
            .partition_point(|edge| edge.origin.as_str() < source);
        for edge in &snapshot.edges[start..] {
            if edge.origin != source {
                break;
            }
            let Some(target) = visible_node(&edge.target) else {
                continue;
            };
            if edge.observed_at > at {
                continue;
            }
            if !view.contains_visible_edge(edge)? {
                return Err(GraphError::Contract);
            }
            if inspected == budget.edges {
                result.truncated = true;
                return Ok(result);
            }
            inspected += 1;
            if !seen.contains(edge.target.as_str()) {
                if seen.len() == budget.nodes {
                    result.truncated = true;
                    continue;
                }
                let memory = checked_memory(
                    view.visible_memory(&edge.target)?,
                    Some(target),
                    &result.checkpoint.binding.scope,
                )?
                .ok_or(GraphError::Contract)?;
                result.memories.push(memory);
                seen.insert(edge.target.as_str());
                queue.push_back((edge.target.as_str(), depth + 1));
            }
            result.edges.push(edge.clone());
        }
    }
    Ok(result)
}

fn checked_memory<T>(
    memory: Option<Memory<T>>,
    head: Option<&Node>,
    scope: &Scope,
) -> Result<Option<Memory<T>>, GraphError> {
    match (memory, head) {
        (Some(memory), Some(head)) if &memory.scope == scope && &memory.head == head => {
            Ok(Some(memory))
        }
        (None, None) => Ok(None),
        _ => Err(GraphError::Contract),
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::expect_used)]

    use super::*;

    const LIMITS: Limits = Limits { nodes: 4, edges: 4 };

    fn fixture() -> Snapshot {
        Snapshot {
            binding: Binding {
                scope: Scope {
                    tenant: "t".into(),
                    project: "p".into(),
                },
                store_id: "example".into(),
                revision: 2,
            },
            observed_at: 3,
            nodes: vec![
                Node {
                    memory_id: "b".into(),
                    revision: 2,
                    visible_from: 2,
                    visible_until: 55,
                },
                Node {
                    memory_id: "a".into(),
                    revision: 1,
                    visible_from: 3,
                    visible_until: 50,
                },
            ],
            edges: vec![Edge {
                origin: "a".into(),
                origin_revision: 1,
                target: "b".into(),
                target_revision: 2,
                relation: Relation::RelatedTo,
                source_id: "reference".into(),
                evidence_sha256: format!("sha256:{}", "a".repeat(64)),
                observed_at: 3,
            }],
        }
    }

    #[test]
    fn canonical_digest_matches_python_reference() {
        let mut snapshot = fixture();
        normalize(&mut snapshot, LIMITS).expect("validated topology");
        assert_eq!(
            checkpoint(&snapshot).expect("digest").digest,
            "294b7197b1764ecd468495b2c9d1b13db6c5750bcbed69f3d382d24bd2f41ae2"
        );
    }

    #[test]
    fn rejects_inexact_topology() {
        let mut snapshot = fixture();
        snapshot.nodes.push(snapshot.nodes[0].clone());
        assert_eq!(normalize(&mut snapshot, LIMITS), Err(GraphError::Contract));

        let mut snapshot = fixture();
        snapshot.edges[0].target_revision += 1;
        assert_eq!(normalize(&mut snapshot, LIMITS), Err(GraphError::Contract));

        let mut snapshot = fixture();
        snapshot.edges[0].observed_at = 51;
        assert_eq!(normalize(&mut snapshot, LIMITS), Err(GraphError::Contract));

        let mut snapshot = fixture();
        snapshot.edges[0].evidence_sha256 = "sha256:wrong".into();
        assert_eq!(normalize(&mut snapshot, LIMITS), Err(GraphError::Contract));
    }

    #[test]
    fn checkpoint_covers_retained_edges_and_scope() {
        let mut snapshot = fixture();
        normalize(&mut snapshot, LIMITS).expect("validated topology");
        let check = checkpoint(&snapshot).expect("checkpoint");
        let row = (
            snapshot.binding.scope.tenant.clone(),
            snapshot.binding.scope.project.clone(),
            snapshot.binding.store_id,
            snapshot.binding.revision,
            snapshot.observed_at,
            check.digest,
            snapshot
                .nodes
                .into_iter()
                .map(|node| {
                    RetainedNode(
                        node.memory_id,
                        node.revision,
                        node.visible_from,
                        node.visible_until,
                    )
                })
                .collect::<Vec<_>>(),
            Vec::new(),
        );
        let wrong_scope = Scope {
            tenant: "other".into(),
            project: "p".into(),
        };
        assert_eq!(
            retained(&wrong_scope, vec![row.clone()], LIMITS),
            Err(GraphError::Contract)
        );
        assert_eq!(
            retained(&snapshot.binding.scope, vec![row], LIMITS),
            Err(GraphError::Unavailable)
        );
    }

    #[test]
    #[ignore = "requires authenticated disposable Neo4j"]
    fn foreign_relationship_rolls_back_scoped_replacement() {
        let port = std::env::var("WRIT_M8_NEO4J_PORT").expect("test port");
        let path = std::env::var_os("WRIT_M8_NEO4J_PASSWORD_FILE").expect("password file");
        let password = std::fs::read_to_string(path).expect("password");
        let query = QueryApi::loopback(
            format!("127.0.0.1:{port}")
                .parse()
                .expect("loopback address"),
            "neo4j",
            password.trim_end_matches(['\n', '\r']),
            Duration::from_secs(30),
        )
        .expect("test client");
        let graph = Neo4jGraphPort::new(query, LIMITS).expect("GraphPort");
        let runtime = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .expect("test runtime");
        runtime.block_on(async {
            graph.initialize_schema().await.expect("schema");
            let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).expect("clock").as_nanos();
            let mut snapshot = fixture();
            snapshot.binding.scope.project = format!("guard-{now}");
            let check = graph.publish(snapshot.clone(), None).await.expect("first snapshot");
            let params = json!({"project": check.binding.scope.project});
            graph.query.statement::<Vec<Value>>(
                "MATCH (slot:WritRecallScope {tenant:'t',project:$project})-[:WRIT_RECALL_CONTAINS]->(node:WritRecallNode {memory_id:'a'})
                 CREATE (foreign:WritRecallScope {tenant:'foreign',project:$project})-[:WRIT_RECALL_CONTAINS]->(node)",
                &params,
            ).await.expect("foreign containment fixture");

            let mut replacement = snapshot.clone();
            replacement.binding.revision += 1;
            assert_eq!(graph.publish(replacement.clone(), Some(&check)).await, Err(GraphError::Unavailable));
            assert_eq!(graph.publish(snapshot, None).await.expect("rollback retained topology"), check);

            graph.query.statement::<Vec<Value>>(
                "MATCH (foreign:WritRecallScope {tenant:'foreign',project:$project})-[member:WRIT_RECALL_CONTAINS]->()
                 DELETE member, foreign",
                &params,
            ).await.expect("remove foreign containment");
            let latest = graph.publish(replacement, Some(&check)).await.expect("replacement after repair");
            graph.verify_restore_candidate(&latest).await.expect("new checkpoint");
            graph.query.statement::<Vec<Value>>(
                "MATCH (slot:WritRecallScope {tenant:'t',project:$project})-[:WRIT_RECALL_CONTAINS]->(node:WritRecallNode {memory_id:'a'})
                 SET node.unexpected = true",
                &params,
            ).await.expect("inject unexpected retained property");
            assert_eq!(graph.verify_restore_candidate(&latest).await, Err(GraphError::Contract));
            graph.query.statement::<Vec<Value>>(
                "MATCH (slot:WritRecallScope {tenant:'t',project:$project})-[:WRIT_RECALL_CONTAINS]->(node:WritRecallNode {memory_id:'a'})
                 REMOVE node.unexpected",
                &params,
            ).await.expect("restore retained property set");
            graph.verify_restore_candidate(&latest).await.expect("exact retained checkpoint");
        });
    }
}
