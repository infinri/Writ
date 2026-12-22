//! Read-only adapter for the version-one SQLiteRecall scope image.
use std::collections::{HashMap, HashSet};
use std::ops::Range;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

use rusqlite::blob::Blob;
use rusqlite::{params, Connection, OpenFlags, OptionalExtension};
use serde::{Deserialize, Serialize};
use serde_json::value::RawValue;
use sha2::{digest::Output, Digest, Sha256};
use std::fmt::Write;

use crate::graph::{digest_valid, identifier};
use crate::{
    AuthorityReadPort, AuthorityView, Binding, Checkpoint, Edge, GraphError, Limits, Memory,
    Neo4jGraphPort, Node, Relation, Scope, Snapshot,
};

#[path = "sqlite_writer.rs"]
mod writer;
pub use writer::{
    ConsentedMemory, CorrectionEvidence, CorrectionRequest, HeadBinding, RemovalRequest,
    RemovalStep, SqliteAuthorityWriter, SqliteCleanupPlan, SqliteOperationReceipt,
    VisibilityRequest,
};

/// Existing SQLite authority file for one caller-pinned scope and store generation.
/// The service owns the file and its directory and supplies authenticated scope and time.
pub struct SqliteAuthority {
    path: PathBuf,
    scope: Scope,
    store_id: String,
    max_state_bytes: i64,
    index: Mutex<Option<Arc<ValidatedIndex>>>,
    retain_metadata: bool,
}

const HASH_CHUNK_BYTES: usize = 64 * 1024;

struct StateRow {
    rowid: i64,
    binding: Binding,
    digest: String,
    bytes: usize,
}

impl SqliteAuthority {
    /// Configure bounded, read-only access. Each read opens the existing database
    /// afresh and obtains the state and revision from one SQLite snapshot.
    pub fn new(
        path: &Path,
        scope: Scope,
        store_id: String,
        max_state_bytes: usize,
    ) -> Result<Self, GraphError> {
        if path.as_os_str().is_empty()
            || !scope.valid()
            || !identifier(&store_id)
            || max_state_bytes == 0
        {
            return Err(GraphError::Contract);
        }
        Ok(Self {
            index: Mutex::new(None),
            retain_metadata: false,
            path: std::path::absolute(path).map_err(|_| GraphError::Unavailable)?,
            scope,
            store_id,
            max_state_bytes: max_state_bytes
                .try_into()
                .map_err(|_| GraphError::Contract)?,
        })
    }
}

#[path = "sqlite_source_impact.rs"]
mod source_impact;

impl Neo4jGraphPort {
    /// Delivers one revision from the current SQLite authority to the fenced graph.
    /// The service supplies the authorized scope, generation, revision and trusted
    /// observation time. Queued work carries these identifiers and no memory content.
    /// Repeat with the same binding, time and predecessor after a lost response.
    pub async fn publish_authority_revision(
        &self,
        authority: &SqliteAuthority,
        expected: &Binding,
        at: i64,
        previous: Option<&Checkpoint>,
    ) -> Result<Checkpoint, GraphError> {
        let snapshot = authority.with_verified_content(&expected.scope, at, |_, index, _, _| {
            if &index.binding != expected {
                return Err(GraphError::Unavailable);
            }
            index.projection_snapshot(at, self.limits())
        })?;
        self.publish(snapshot, previous).await
    }
}

/// State and receipt commitments retained by the external restore coordinator.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct SqliteRestoreCheckpoint {
    /// Exact authoritative scope, store generation and revision.
    pub binding: Binding,
    /// Digest of the version-one scoped SQLite image.
    pub state_sha256: String,
    /// Digest of the ordered mutation receipts from the same transaction.
    pub operations_sha256: String,
}

impl SqliteAuthority {
    /// Compute both state and operation receipt commitments from a single transaction.
    pub fn restore_checkpoint(&self) -> Result<SqliteRestoreCheckpoint, GraphError> {
        self.with_verified_content(&self.scope, 0, |db, index, _, state_sha256| {
            restore_checkpoint(db, index.binding.clone(), state_sha256)
        })
    }

    /// Export bounded topology only when the staged authority matches both
    /// independently retained commitments in the same transaction.
    pub fn restore_projection_snapshot(
        &self,
        expected: &SqliteRestoreCheckpoint,
        at: i64,
        limits: Limits,
    ) -> Result<Snapshot, GraphError> {
        self.with_verified_content(&expected.binding.scope, at, |db, index, _, state_sha256| {
            if restore_checkpoint(db, index.binding.clone(), state_sha256)? != *expected {
                return Err(GraphError::Unavailable);
            }
            index.projection_snapshot(at, limits)
        })
    }

    fn with_verified_state<T>(
        &self,
        scope: &Scope,
        at: i64,
        finish: impl FnOnce(&Connection, Arc<ValidatedIndex>, &str, String) -> Result<T, GraphError>,
    ) -> Result<T, GraphError> {
        self.read_transaction(scope, at, |db| self.verified_row(db, finish))
    }

    fn read_transaction<T>(
        &self,
        scope: &Scope,
        at: i64,
        read: impl FnOnce(&Connection) -> Result<T, GraphError>,
    ) -> Result<T, GraphError> {
        if scope != &self.scope || at < 0 {
            return Err(GraphError::Contract);
        }
        let unavailable = |_| GraphError::Unavailable;
        let mut db = Connection::open_with_flags(
            &self.path,
            OpenFlags::SQLITE_OPEN_READ_ONLY
                | OpenFlags::SQLITE_OPEN_NO_MUTEX
                | OpenFlags::SQLITE_OPEN_NOFOLLOW,
        )
        .map_err(unavailable)?;
        db.pragma_update(None, "trusted_schema", false)
            .map_err(unavailable)?;
        let tx = db.transaction().map_err(unavailable)?;
        read(&tx)
    }

    fn verified_row<T>(
        &self,
        tx: &Connection,
        finish: impl FnOnce(&Connection, Arc<ValidatedIndex>, &str, String) -> Result<T, GraphError>,
    ) -> Result<T, GraphError> {
        self.verified_image(tx, self.state_row(tx)?, finish)
    }

    fn state_row(&self, tx: &Connection) -> Result<StateRow, GraphError> {
        let (rowid, revision, digest, bytes) = tx.query_one(
            "SELECT _rowid_, revision, state_sha256, octet_length(state) FROM main.recall_state
             WHERE row_id=1 AND schema_version=1 AND tenant=?1 AND project=?2 AND store_id=?3
               AND revision>=0 AND typeof(state)='text' AND length(state_sha256)=64 AND octet_length(state) BETWEEN 1 AND ?4
               AND EXISTS (SELECT 1 FROM main.sqlite_schema WHERE name='recall_state' AND type='table')",
            params![self.scope.tenant, self.scope.project, self.store_id, self.max_state_bytes],
            |r| Ok((r.get(0)?,r.get(1)?,r.get(2)?,r.get::<_,i64>(3)?))
        ).map_err(|_|GraphError::Unavailable)?;
        Ok(StateRow {
            rowid,
            binding: Binding {
                scope: self.scope.clone(),
                store_id: self.store_id.clone(),
                revision,
            },
            digest,
            bytes: bytes.try_into().map_err(|_| GraphError::Unavailable)?,
        })
    }

    fn verified_image<T>(
        &self,
        tx: &Connection,
        row: StateRow,
        finish: impl FnOnce(&Connection, Arc<ValidatedIndex>, &str, String) -> Result<T, GraphError>,
    ) -> Result<T, GraphError> {
        let unavailable = |_| GraphError::Unavailable;
        let mut statement = tx
            .prepare("SELECT state FROM main.recall_state WHERE _rowid_=?1")
            .map_err(unavailable)?;
        let mut rows = statement.query([row.rowid]).map_err(unavailable)?;
        let raw = rows
            .next()
            .map_err(unavailable)?
            .ok_or(GraphError::Unavailable)?
            .get_ref(0)
            .map_err(unavailable)?
            .as_str()
            .map_err(|_| GraphError::Unavailable)?;
        if !matches_digest(&state_digest(&row.binding, raw)?, &row.digest) {
            return Err(GraphError::Unavailable);
        }
        let index = self.validated_index(row.binding, &row.digest, raw)?;
        finish(tx, index, raw, row.digest)
    }

    fn with_verified_content<T>(
        &self,
        scope: &Scope,
        at: i64,
        finish: impl FnOnce(
            &Connection,
            Arc<ValidatedIndex>,
            Content<'_>,
            String,
        ) -> Result<T, GraphError>,
    ) -> Result<T, GraphError> {
        self.read_transaction(scope, at, |db| {
            let row = self.state_row(db)?;
            if row.bytes > HASH_CHUNK_BYTES {
                let prior = self
                    .index
                    .lock()
                    .map_err(|_| GraphError::Unavailable)?
                    .as_ref()
                    .filter(|prior| prior.binding == row.binding && prior.digest == row.digest)
                    .cloned();
                if let Some(index) = prior {
                    // SQLite exposes physical bytes through incremental I/O. Version one
                    // hashes UTF-8, so other database encodings use SQLite's text conversion.
                    let encoding: String = db
                        .pragma_query_value(None, "encoding", |r| r.get(0))
                        .map_err(|_| GraphError::Unavailable)?;
                    if encoding == "UTF-8" {
                        let blob = db
                            .blob_open("main", "recall_state", "state", row.rowid, true)
                            .map_err(|_| GraphError::Unavailable)?;
                        if blob.len() != row.bytes {
                            return Err(GraphError::Unavailable);
                        }
                        let mut hash = state_hasher(&row.binding)?;
                        let mut chunk = vec![0u8; HASH_CHUNK_BYTES];
                        for offset in (0..blob.len()).step_by(HASH_CHUNK_BYTES) {
                            let size = HASH_CHUNK_BYTES.min(blob.len() - offset);
                            blob.read_at_exact(&mut chunk[..size], offset)
                                .map_err(|_| GraphError::Unavailable)?;
                            hash.update(&chunk[..size]);
                        }
                        if !matches_digest(&hash.finalize(), &row.digest) {
                            return Err(GraphError::Unavailable);
                        }
                        return finish(db, index, Content::Incremental(blob), row.digest);
                    }
                }
            }
            self.verified_image(db, row, |db, index, raw, digest| {
                finish(db, index, Content::Image(raw), digest)
            })
        })
    }

    // The caller has hashed the complete row, including its scope, generation and
    // revision. Cold readers share a single validation, and the lock is released
    // before a reader copies any content or checks the operation journal.
    fn validated_index(
        &self,
        binding: Binding,
        digest: &str,
        raw: &str,
    ) -> Result<Arc<ValidatedIndex>, GraphError> {
        let mut retained = self.index.lock().map_err(|_| GraphError::Unavailable)?;
        if let Some(prior) = retained.as_ref() {
            if prior.binding == binding && prior.digest == digest {
                return Ok(Arc::clone(prior));
            }
        }
        let state: State = serde_json::from_str(raw).map_err(|_| GraphError::Unavailable)?;
        let index = Arc::new(state.index(binding, digest, raw, self.retain_metadata)?);
        // An already pinned, older read may reach this lock after a newer one.
        if retained
            .as_ref()
            .is_none_or(|prior| prior.binding.revision <= index.binding.revision)
        {
            *retained = Some(Arc::clone(&index));
        }
        Ok(index)
    }
}

#[path = "sqlite_metadata.rs"]
mod metadata;
use metadata::ManagementMetadata;
pub use metadata::SqliteMetadataAuthority;

impl AuthorityReadPort for SqliteAuthority {
    type View<'a> = SqliteAuthorityView;

    fn read_view(&self, scope: &Scope, at: i64) -> Result<Self::View<'_>, GraphError> {
        self.with_verified_state(scope, at, |_, index, raw, _| {
            SqliteAuthorityView::new(index, at, raw)
        })
    }

    fn with_read_view<'a, T>(
        &'a self,
        scope: &Scope,
        at: i64,
        read: impl FnOnce(
            &dyn AuthorityView<Payload = <Self::View<'a> as AuthorityView>::Payload>,
        ) -> Result<T, GraphError>,
    ) -> Result<T, GraphError> {
        self.with_verified_content(scope, at, |_, index, content, _| {
            read(&IndexedView { index, at, content })
        })
    }
}

fn journal_present(db: &Connection) -> Result<bool, GraphError> {
    let table: Option<String> = db
        .query_one(
            "SELECT type FROM main.sqlite_schema WHERE name='recall_operation'",
            [],
            |row| row.get(0),
        )
        .optional()
        .map_err(|_| GraphError::Unavailable)?;
    match table.as_deref() {
        None => Ok(false),
        Some("table") => Ok(true),
        Some(_) => Err(GraphError::Unavailable),
    }
}

fn restore_checkpoint(
    db: &Connection,
    binding: Binding,
    state_sha256: String,
) -> Result<SqliteRestoreCheckpoint, GraphError> {
    let unavailable = |_| GraphError::Unavailable;
    let mut digest = Sha256::new().chain_update(b"writ-recall-restore-operations/1\0");
    if journal_present(db)? {
        let mut statement = db.prepare("SELECT id, fingerprint, committed_revision FROM main.recall_operation ORDER BY id COLLATE BINARY").map_err(unavailable)?;
        let mut rows = statement.query([]).map_err(unavailable)?;
        let mut previous = String::new();
        while let Some(row) = rows.next().map_err(unavailable)? {
            let id: String = row.get(0).map_err(unavailable)?;
            let fingerprint: String = row.get(1).map_err(unavailable)?;
            let revision: i64 = row.get(2).map_err(unavailable)?;
            if !identifier(&id)
                || previous >= id
                || !digest_valid(&fingerprint)
                || !(0..=binding.revision).contains(&revision)
            {
                return Err(GraphError::Unavailable);
            }
            let bytes = serde_json::to_vec(&(&id, fingerprint, revision))
                .map_err(|_| GraphError::Contract)?;
            digest.update(bytes);
            digest.update(b"\n");
            previous = id;
        }
    }
    let operations_sha256 = hex_digest(&digest.finalize())?;
    Ok(SqliteRestoreCheckpoint {
        binding,
        state_sha256,
        operations_sha256,
    })
}

struct IndexedMemory {
    head: Node,
    text: Range<usize>,
    slot: usize,
}

// Only payload-free topology and locations in an exact hashed image survive a read.
struct ValidatedIndex {
    binding: Binding,
    digest: String,
    memories: HashMap<String, IndexedMemory>,
    edges: HashSet<Edge>,
    metadata: Vec<ManagementMetadata>,
}

impl ValidatedIndex {
    fn projection_snapshot(&self, at: i64, limits: Limits) -> Result<Snapshot, GraphError> {
        if !(1..=100_000).contains(&limits.nodes) || !(1..=100_000).contains(&limits.edges) {
            return Err(GraphError::Contract);
        }
        let mut nodes: Vec<_> = self
            .memories
            .values()
            .filter(|m| m.head.visible_until > at)
            .take(limits.nodes + 1)
            .map(|m| m.head.clone())
            .collect();
        let mut edges: Vec<_> = self
            .edges
            .iter()
            .filter(|edge| {
                let retained = |id: &str| {
                    self.memories
                        .get(id)
                        .is_some_and(|m| m.head.visible_until > at)
                };
                retained(&edge.origin) && retained(&edge.target)
            })
            .take(limits.edges + 1)
            .cloned()
            .collect();
        if nodes.len() > limits.nodes || edges.len() > limits.edges {
            return Err(GraphError::Unavailable);
        }
        nodes.sort_unstable_by(|a, b| a.memory_id.cmp(&b.memory_id));
        edges.sort_unstable_by(|a, b| a.traversal_order().cmp(&b.traversal_order()));
        Ok(Snapshot {
            binding: self.binding.clone(),
            observed_at: at,
            nodes,
            edges,
        })
    }
}

/// Content and evidence materialized from one verified SQLite read.
pub type SqliteAuthorityView = IndexedView<VisibleContent>;

/// Indexed view of one authority snapshot.
pub struct IndexedView<C> {
    index: Arc<ValidatedIndex>,
    at: i64,
    content: C,
}

/// Visible payload ranges retained in a detached authority view.
pub struct VisibleContent {
    text: String,
    offsets: Vec<Range<usize>>,
}

enum Content<'a> {
    Image(&'a str),
    Incremental(Blob<'a>),
}

trait PayloadText {
    fn read_text(&self, memory: &IndexedMemory) -> Result<String, GraphError>;
}

impl PayloadText for VisibleContent {
    fn read_text(&self, memory: &IndexedMemory) -> Result<String, GraphError> {
        let raw = self
            .text
            .get(self.offsets[memory.slot].clone())
            .ok_or(GraphError::Unavailable)?;
        serde_json::from_str(raw).map_err(|_| GraphError::Unavailable)
    }
}

impl PayloadText for Content<'_> {
    fn read_text(&self, memory: &IndexedMemory) -> Result<String, GraphError> {
        match self {
            Content::Image(raw) => serde_json::from_str(
                raw.get(memory.text.clone())
                    .ok_or(GraphError::Unavailable)?,
            ),
            Content::Incremental(blob) => {
                let mut bytes = vec![0; memory.text.len()];
                blob.read_at_exact(&mut bytes, memory.text.start)
                    .map_err(|_| GraphError::Unavailable)?;
                serde_json::from_slice(&bytes)
            }
        }
        .map_err(|_| GraphError::Unavailable)
    }
}

impl SqliteAuthorityView {
    fn new(index: Arc<ValidatedIndex>, at: i64, raw: &str) -> Result<Self, GraphError> {
        let visible = || {
            index
                .memories
                .values()
                .filter(|memory| memory.head.visible(at))
        };
        let mut visible_text =
            String::with_capacity(visible().map(|memory| memory.text.len()).sum());
        let mut text_offsets = vec![0..0; index.memories.len()];
        for memory in visible() {
            let text = raw
                .get(memory.text.clone())
                .ok_or(GraphError::Unavailable)?;
            let start = visible_text.len();
            visible_text.push_str(text);
            text_offsets[memory.slot] = start..visible_text.len();
        }
        Ok(Self {
            index,
            at,
            content: VisibleContent {
                text: visible_text,
                offsets: text_offsets,
            },
        })
    }

    /// Export the payload-free projection, including heads becoming visible later
    /// within their consent interval, from this exact materialized view.
    pub fn projection_snapshot(&self, limits: Limits) -> Result<Snapshot, GraphError> {
        self.index.projection_snapshot(self.at, limits)
    }
}

impl<C> IndexedView<C> {
    fn visible_head(&self, id: &str) -> Option<&IndexedMemory> {
        self.index
            .memories
            .get(id)
            .filter(|memory| memory.head.visible(self.at))
    }

    fn visible_edge(&self, edge: &Edge) -> bool {
        edge.observed_at <= self.at
            && self.index.edges.contains(edge)
            && self.visible_head(&edge.origin).is_some()
            && self.visible_head(&edge.target).is_some()
    }
}

impl<C: PayloadText> AuthorityView for IndexedView<C> {
    type Payload = String;

    fn binding(&self) -> &Binding {
        &self.index.binding
    }
    fn observed_at(&self) -> i64 {
        self.at
    }

    fn visible_memory(&self, id: &str) -> Result<Option<Memory<String>>, GraphError> {
        let Some(memory) = self.visible_head(id) else {
            return Ok(None);
        };
        Ok(Some(Memory {
            scope: self.binding().scope.clone(),
            head: memory.head.clone(),
            value: self.content.read_text(memory)?,
        }))
    }

    fn contains_visible_edge(&self, edge: &Edge) -> Result<bool, GraphError> {
        Ok(self.visible_edge(edge))
    }
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
struct Evidence {
    source_id: String,
    evidence_sha256: String,
    observed_at: i64,
}

impl Evidence {
    fn valid(&self) -> bool {
        self.observed_at >= 0
            && crate::graph::source_id_valid(&self.source_id)
            && self
                .evidence_sha256
                .strip_prefix("sha256:")
                .is_some_and(digest_valid)
    }
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
struct Consent {
    scope: Scope,
    consent_id: String,
    subject_id: String,
    memory_id: String,
    revision: i64,
    evidence: Evidence,
    content_sha256: String,
    granted_at: i64,
    expires_at: i64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    confidence_basis_points: Option<u16>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    record_kind: Option<RecordKind>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    knowledge_class: Option<KnowledgeClass>,
}

#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
enum KnowledgeClass {
    Fact,
    Claim,
    LowConfidenceInference,
}

impl Consent {
    fn valid_class(&self) -> bool {
        let class_bound = match self.record_kind {
            None => self.knowledge_class.is_none(),
            Some(RecordKind::Decision | RecordKind::Experience) => true,
            Some(_) => self.knowledge_class.is_some(),
        };
        class_bound
            && (self.knowledge_class != Some(KnowledgeClass::LowConfidenceInference)
                || self.confidence_basis_points.is_some())
    }

    fn reported_class(&self) -> Option<KnowledgeClass> {
        self.record_kind
            .map(|_| self.knowledge_class.unwrap_or(KnowledgeClass::Claim))
    }
}

/// Advisory project knowledge with an independently consented source document.
#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
enum RecordKind {
    Decision,
    Experience,
    Preference,
    ToolOutcome,
    EvidenceObservation,
    ArchitectureConstraint,
    SessionNote,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct StoredMemory<'a> {
    consent: Consent,
    #[serde(borrow)]
    text: &'a RawValue,
    retained_until: i64,
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
struct StoredEdge {
    scope: Scope,
    origin: String,
    origin_revision: i64,
    target: String,
    target_revision: i64,
    relation: Relation,
    evidence: Evidence,
}

type State<'a> = StateImage<StoredMemory<'a>>;

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct StateImage<M> {
    #[serde(
        alias = "managed_records",
        alias = "lifecycle_records",
        alias = "correction_records",
        alias = "capture_records",
        alias = "review_records"
    )]
    memories: Vec<M>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    visibility_history: Vec<VisibilityChange>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    removal_history: Vec<writer::RemovalEvent>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    correction_history: Vec<writer::CorrectionEvent>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    capture_history: Vec<writer::CaptureEvent>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    source_reviews: Vec<SourceReview>,
    expired: Vec<(Consent, i64)>,
    edges: Vec<StoredEdge>,
    revoked: Vec<(String, i64)>,
    deleted: Vec<String>,
    deleted_consents: Vec<String>,
    purged_through: i64,
    receipts: Vec<CleanupReceipt>,
}

/// Revisions that depended on evidence covered by a committed source purge.
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct SourceReview {
    purge_digest: String,
    committed_revision: i64,
    revisions: Vec<(String, i64)>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    edge_fence: Option<SourceEdgeFence>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct SourceEdgeFence {
    through: i64,
    members: Vec<String>,
}

fn source_edge_fences(events: &[SourceReview]) -> Result<HashMap<&str, i64>, GraphError> {
    let mut result = HashMap::new();
    for fence in events.iter().filter_map(|event| event.edge_fence.as_ref()) {
        if fence.through < 0
            || fence.members.is_empty()
            || fence.members.windows(2).any(|w| w[0] >= w[1])
        {
            return Err(GraphError::Unavailable);
        }
        for member in &fence.members {
            if !digest_valid(member) {
                return Err(GraphError::Unavailable);
            }
            let cutoff = result.entry(member.as_str()).or_insert(fence.through);
            *cutoff = (*cutoff).max(fence.through);
        }
    }
    Ok(result)
}

fn erased_edge(fences: &HashMap<&str, i64>, evidence: &Evidence) -> Result<bool, GraphError> {
    if fences.is_empty() {
        return Ok(false);
    }
    let mut hash = Sha256::new();
    hash.update(evidence.source_id.as_bytes());
    hash.update([0]);
    hash.update(evidence.evidence_sha256.as_bytes());
    let member = hex_digest(&hash.finalize())?;
    Ok(fences
        .get(member.as_str())
        .is_some_and(|through| evidence.observed_at <= *through))
}

fn reviewed_revisions(
    events: &[SourceReview],
    revision: i64,
) -> Result<HashSet<(&str, i64)>, GraphError> {
    let mut marked = HashSet::new();
    let mut purges = HashSet::new();
    let mut previous = 0;
    for event in events {
        if !digest_valid(&event.purge_digest)
            || !purges.insert(&event.purge_digest)
            || event.committed_revision <= previous
            || event.committed_revision > revision
            || event.revisions.is_empty() && event.edge_fence.is_none()
            || event.revisions.windows(2).any(|w| w[0] >= w[1])
        {
            return Err(GraphError::Unavailable);
        }
        previous = event.committed_revision;
        for (id, version) in &event.revisions {
            if !identifier(id) || *version < 1 {
                return Err(GraphError::Unavailable);
            }
            marked.insert((id.as_str(), *version));
        }
    }
    Ok(marked)
}

/// An immutable visibility transition recorded with the corresponding receipt.
#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct VisibilityChange {
    memory_id: String,
    head_revision: i64,
    archived: bool,
    actor: String,
    at: i64,
    committed_revision: i64,
    operation_id: String,
}

fn valid_actor(actor: &str) -> bool {
    !actor.is_empty()
        && actor.len() <= 64
        && actor
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-'))
}

fn archived_ids(events: &[VisibilityChange], revision: i64) -> Result<HashSet<&str>, GraphError> {
    let mut archived = HashSet::new();
    let mut operations = HashSet::new();
    let mut previous = 0;
    for event in events {
        if !identifier(&event.memory_id)
            || !identifier(&event.operation_id)
            || !valid_actor(&event.actor)
            || event.at < 0
            || event.head_revision < 1
            || event.committed_revision <= previous
            || event.committed_revision > revision
            || !operations.insert(&event.operation_id)
        {
            return Err(GraphError::Unavailable);
        }
        previous = event.committed_revision;
        let changed = if event.archived {
            archived.insert(event.memory_id.as_str())
        } else {
            archived.remove(event.memory_id.as_str())
        };
        if !changed {
            return Err(GraphError::Unavailable);
        }
    }
    Ok(archived)
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
struct CleanupReceipt {
    plan: CleanupPlan,
    committed_revision: i64,
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[serde(untagged, deny_unknown_fields)]
enum CleanupPlan {
    Deletion {
        scope: Scope,
        store_id: String,
        revision: i64,
        memory_id: String,
    },
    Retention {
        scope: Scope,
        store_id: String,
        revision: i64,
        at: i64,
        report: RetentionReport,
    },
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
struct RetentionReport {
    removed_revisions: u64,
    removed_edges: u64,
}

impl CleanupReceipt {
    fn valid(&self, binding: &Binding, deleted: &HashSet<String>, purged_through: i64) -> bool {
        let (scope, store, revision) = match &self.plan {
            CleanupPlan::Deletion {
                scope,
                store_id,
                revision,
                memory_id,
            } if deleted.contains(memory_id) => (scope, store_id, revision),
            CleanupPlan::Retention {
                scope,
                store_id,
                revision,
                at,
                report,
            } if (0..=purged_through).contains(at)
                && report.removed_edges <= i64::MAX as u64
                && report.removed_revisions <= i64::MAX as u64 =>
            {
                (scope, store_id, revision)
            }
            _ => return false,
        };
        scope == &binding.scope
            && store == &binding.store_id
            && *revision >= 0
            && revision.checked_add(1) == Some(self.committed_revision)
            && self.committed_revision <= binding.revision
    }
}

struct Revision<'a> {
    consent: Consent,
    retained_until: i64,
    text: Option<&'a RawValue>,
}

impl State<'_> {
    fn index(
        self,
        binding: Binding,
        digest: &str,
        raw: &str,
        retain_metadata: bool,
    ) -> Result<ValidatedIndex, GraphError> {
        let invalid = GraphError::Unavailable;
        if self.purged_through < 0 {
            return Err(invalid);
        }
        // A visibility history always uses the managed shape. A legacy
        // reader cannot recognize it and must never see an inactive head.
        #[derive(Deserialize)]
        struct WireShape {
            managed_records: Option<serde::de::IgnoredAny>,
            lifecycle_records: Option<serde::de::IgnoredAny>,
            correction_records: Option<serde::de::IgnoredAny>,
            capture_records: Option<serde::de::IgnoredAny>,
            review_records: Option<serde::de::IgnoredAny>,
        }
        let shape: WireShape = serde_json::from_str(raw).map_err(|_| invalid)?;
        let reviewed = !self.source_reviews.is_empty();
        let marks = reviewed_revisions(&self.source_reviews, binding.revision)?;
        let edge_fences = source_edge_fences(&self.source_reviews)?;
        let captured = !self.capture_history.is_empty();
        let corrected = !self.correction_history.is_empty();
        if shape.review_records.is_some() != reviewed
            || shape.capture_records.is_some() != (!reviewed && captured)
            || shape.correction_records.is_some() != (!reviewed && !captured && corrected)
            || shape.lifecycle_records.is_some()
                != (!reviewed && !captured && !corrected && !self.removal_history.is_empty())
            || shape.managed_records.is_some()
                != (!reviewed
                    && !captured
                    && !corrected
                    && self.removal_history.is_empty()
                    && !self.visibility_history.is_empty())
        {
            return Err(invalid);
        }
        let mut captures = HashMap::new();
        let mut prior_capture = 0;
        for event in &self.capture_history {
            if !event.valid(prior_capture, binding.revision)
                || captures.insert(event.memory_id.as_str(), event).is_some()
            {
                return Err(invalid);
            }
            prior_capture = event.committed_revision;
        }
        let mut prior_correction = 0;
        for event in &self.correction_history {
            if !event.valid(prior_correction, binding.revision) {
                return Err(invalid);
            }
            prior_correction = event.committed_revision;
        }
        let mut archived = archived_ids(&self.visibility_history, binding.revision)?;
        archived
            .extend(writer::pending_removals(&self.removal_history, binding.revision)?.into_keys());
        let deleted = unique_ids(self.deleted)?;
        let deleted_consents = unique_ids(self.deleted_consents)?;
        let mut committed_cleanups = HashSet::new();
        for receipt in &self.receipts {
            if !receipt.valid(&binding, &deleted, self.purged_through)
                || !committed_cleanups.insert(receipt.committed_revision)
            {
                return Err(invalid);
            }
        }
        let mut revocations = HashMap::new();
        for (consent_id, time) in self.revoked {
            if time < 0 || revocations.insert(consent_id, time).is_some() {
                return Err(invalid);
            }
        }
        let present = self.memories.into_iter().map(|item| Revision {
            consent: item.consent,
            retained_until: item.retained_until,
            text: Some(item.text),
        });
        let expired = self
            .expired
            .into_iter()
            .map(|(consent, retained_until)| Revision {
                consent,
                retained_until,
                text: None,
            });
        let mut groups = HashMap::<String, Vec<Revision>>::new();
        let mut retained = HashMap::<String, HashSet<i64>>::new();
        let mut consent_ids = HashSet::new();
        for item in present.chain(expired) {
            let c = &item.consent;
            // Legacy sweeps used the retention deadline alone. Their overdue
            // payloads remain unreadable after consent ends and enter the next
            // sweep. A tombstone needs a real cutoff at or before the sweep.
            let consent_end = c
                .expires_at
                .min(revocations.get(&c.consent_id).copied().unwrap_or(i64::MAX));
            let valid_retention = if item.text.is_some() {
                item.retained_until > self.purged_through
            } else {
                item.retained_until.min(consent_end) <= self.purged_through
            };
            let capture = captures.get(c.memory_id.as_str());
            if c.record_kind != capture.map(|event| event.kind)
                || (c.revision == 1
                    && capture.is_some_and(|event| event.evidence != c.evidence.evidence_sha256))
            {
                return Err(invalid);
            }
            if c.record_kind.is_some()
                && c.evidence.evidence_sha256.strip_prefix("sha256:")
                    != Some(c.content_sha256.as_str())
            {
                return Err(invalid);
            }
            if c.scope != binding.scope
                || !c.valid_class()
                || (c.record_kind == Some(RecordKind::SessionNote)
                    && item.retained_until > c.expires_at)
                || !c.evidence.valid()
                || c.confidence_basis_points
                    .is_some_and(|score| score > 10_000)
                || !identifier(&c.memory_id)
                || !identifier(&c.subject_id)
                || !identifier(&c.consent_id)
                || !digest_valid(&c.content_sha256)
                || c.revision <= 0
                || c.granted_at < 0
                || c.granted_at >= c.expires_at
                || item.retained_until <= c.granted_at.max(c.evidence.observed_at)
                || deleted.contains(&c.memory_id)
                || deleted_consents.contains(&c.consent_id)
                || !consent_ids.insert(c.consent_id.clone())
                || revocations
                    .get(&c.consent_id)
                    .is_some_and(|time| *time < c.granted_at)
                || !valid_retention
            {
                return Err(invalid);
            }
            if let Some(text) = item.text {
                let text: String = serde_json::from_str(text.get()).map_err(|_| invalid)?;
                if text.is_empty()
                    || !matches_digest(&Sha256::digest(text.as_bytes()), &c.content_sha256)
                {
                    return Err(invalid);
                }
                retained
                    .entry(c.memory_id.clone())
                    .or_default()
                    .insert(c.revision);
            }
            groups.entry(c.memory_id.clone()).or_default().push(item);
        }
        if revocations.keys().any(|id| !consent_ids.contains(id)) {
            return Err(invalid);
        }

        if marks.iter().any(|(id, version)| {
            !deleted.contains(*id)
                && !groups
                    .get(*id)
                    .is_some_and(|history| *version as u64 <= history.len() as u64)
        }) {
            return Err(invalid);
        }
        let mut memories = HashMap::new();
        let mut metadata = Vec::new();
        for (id, mut revisions) in groups {
            revisions.sort_unstable_by_key(|item| item.consent.revision);
            if revisions[0].consent.revision != 1
                || revisions.windows(2).any(|pair| {
                    let (left, right) = (&pair[0].consent, &pair[1].consent);
                    right.revision - 1 != left.revision
                        || right.subject_id != left.subject_id
                        || right.record_kind != left.record_kind
                        || (right.record_kind == Some(RecordKind::SessionNote)
                            && (right.expires_at > left.expires_at
                                || pair[1].retained_until > pair[0].retained_until))
                        || right.evidence.observed_at < left.evidence.observed_at
                })
            {
                return Err(invalid);
            }
            let last = revisions.pop().ok_or(invalid)?;
            let c = last.consent;
            let head = Node {
                memory_id: id.clone(),
                revision: c.revision,
                visible_from: c.granted_at.max(c.evidence.observed_at),
                visible_until: c
                    .expires_at
                    .min(last.retained_until)
                    .min(revocations.get(&c.consent_id).copied().unwrap_or(i64::MAX)),
            };
            if head.visible_from < head.visible_until && !archived.contains(id.as_str()) {
                if let Some(text) = last.text {
                    let text = raw.substr_range(text.get()).ok_or(invalid)?.into();
                    let slot = memories.len();
                    if retain_metadata {
                        metadata.push(ManagementMetadata {
                            needs_review: marks.contains(&(id.as_str(), c.revision)),
                            knowledge_class: c.reported_class(),
                            provenance: c.evidence,
                            confidence: c.confidence_basis_points,
                            record_kind: c.record_kind,
                            capture: captures.get(id.as_str()).map(|event| event.provenance()),
                            consent_id: c.consent_id,
                            granted_at: c.granted_at,
                            expires_at: c.expires_at,
                            retained_until: last.retained_until,
                        });
                    }
                    memories.insert(id, IndexedMemory { head, text, slot });
                }
            }
        }

        let mut edges = HashSet::new();
        for row in self.edges {
            if row.scope != binding.scope
                || !row.evidence.valid()
                || erased_edge(&edge_fences, &row.evidence)?
                || row.origin == row.target
                || !retained
                    .get(&row.origin)
                    .is_some_and(|set| set.contains(&row.origin_revision))
                || !retained
                    .get(&row.target)
                    .is_some_and(|set| set.contains(&row.target_revision))
            {
                return Err(invalid);
            }
            if !edges.insert(Edge {
                origin: row.origin,
                origin_revision: row.origin_revision,
                target: row.target,
                target_revision: row.target_revision,
                relation: row.relation,
                observed_at: row.evidence.observed_at,
                evidence_sha256: row.evidence.evidence_sha256,
                source_id: row.evidence.source_id,
            }) {
                return Err(invalid);
            }
        }
        edges.retain(|edge| {
            let Some(source) = memories.get(&edge.origin) else {
                return false;
            };
            let Some(target) = memories.get(&edge.target) else {
                return false;
            };
            let source = &source.head;
            let target = &target.head;
            source.revision == edge.origin_revision
                && target.revision == edge.target_revision
                && edge
                    .observed_at
                    .max(source.visible_from)
                    .max(target.visible_from)
                    < source.visible_until.min(target.visible_until)
        });
        Ok(ValidatedIndex {
            binding,
            digest: digest.into(),
            memories,
            edges,
            metadata,
        })
    }
}

fn state_digest(binding: &Binding, raw: &str) -> Result<Output<Sha256>, GraphError> {
    Ok(state_hasher(binding)?
        .chain_update(raw.as_bytes())
        .finalize())
}

fn state_hasher(binding: &Binding) -> Result<Sha256, GraphError> {
    let header = serde_json::to_vec(&(
        1,
        &binding.scope.tenant,
        &binding.scope.project,
        &binding.store_id,
        binding.revision,
    ))
    .map_err(|_| GraphError::Contract)?;
    Ok(Sha256::new().chain_update(header).chain_update([0]))
}

fn hex_digest(bytes: &Output<Sha256>) -> Result<String, GraphError> {
    let mut encoded = String::with_capacity(64);
    for byte in bytes {
        write!(encoded, "{byte:02x}").map_err(|_| GraphError::Contract)?;
    }
    Ok(encoded)
}

fn matches_digest(actual: &[u8], expected: &str) -> bool {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    expected.len() == actual.len() * 2
        && actual
            .iter()
            .zip(expected.as_bytes().as_chunks::<2>().0)
            .all(|(&byte, pair)| {
                *pair == [HEX[usize::from(byte >> 4)], HEX[usize::from(byte & 15)]]
            })
}

fn unique_ids(ids: Vec<String>) -> Result<HashSet<String>, GraphError> {
    let mut result = HashSet::with_capacity(ids.len());
    for id in ids {
        if !identifier(&id) || !result.insert(id) {
            return Err(GraphError::Unavailable);
        }
    }
    Ok(result)
}
