//! Fenced mutations for an existing service-owned authority.
use std::path::Path;

use rusqlite::{params, Connection, OpenFlags, OptionalExtension, TransactionBehavior};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::{HashMap, HashSet};
use std::fmt::Write;

use super::{
    hex_digest, state_digest, CleanupPlan, CleanupReceipt, Consent, RetentionReport,
    SqliteAuthority, State, StateImage, StoredEdge,
};
use crate::graph::{digest_valid, identifier};
use crate::{Binding, GraphError, Scope};

/// Durable operation identity retained in the existing SQLiteRecall journal.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct SqliteOperationReceipt {
    /// Identifier stable across retries of the operation.
    pub operation_id: String,
    /// Scope, generation and revision at commit.
    pub binding: Binding,
    /// SHA-256 of the canonical mutation request.
    pub fingerprint: String,
}

impl SqliteAuthority {
    /// Discovers an exact committed operation on a fresh read-only authority
    /// snapshot. This also works on stores created before the first receipt.
    pub fn read_operation_receipt(
        &self,
        operation_id: &str,
    ) -> Result<Option<SqliteOperationReceipt>, GraphError> {
        if !identifier(operation_id) {
            return Err(GraphError::Contract);
        }
        self.with_verified_content(&self.scope, 0, |db, index, _, _| {
            if super::journal_present(db)? {
                load_receipt(db, &index.binding, operation_id)
            } else {
                Ok(None)
            }
        })
    }
}

fn load_receipt(
    db: &Connection,
    binding: &Binding,
    operation_id: &str,
) -> Result<Option<SqliteOperationReceipt>, GraphError> {
    let row: Option<(String, i64)> = db
        .query_one(
            "SELECT fingerprint, committed_revision FROM main.recall_operation WHERE id=?1",
            [operation_id],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )
        .optional()
        .map_err(|_| GraphError::Unavailable)?;
    row.map(|(fingerprint, revision)| {
        if !digest_valid(&fingerprint) || !(0..=binding.revision).contains(&revision) {
            return Err(GraphError::Unavailable);
        }
        Ok(SqliteOperationReceipt {
            binding: Binding {
                revision,
                ..binding.clone()
            },
            fingerprint,
            operation_id: operation_id.into(),
        })
    })
    .transpose()
}

/// Write access to a single authority file and generation. The service is
/// responsible for authenticating and authorizing each mutation.
pub struct SqliteAuthorityWriter {
    authority: SqliteAuthority,
}

/// Immutable preview for a specific authority scope, generation and revision.
#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[serde(transparent)]
pub struct SqliteCleanupPlan(CleanupPlan);

#[derive(Deserialize, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
struct ImportMemory {
    consent: Consent,
    text: String,
    retained_until: i64,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Batch {
    memories: Vec<ImportMemory>,
    edges: Vec<StoredEdge>,
}

type Image = StateImage<ImportMemory>;

enum Change {
    Retain(i64),
    Update,
}

enum JournalUpdate {
    Replay,
    ReceiptOnly,
    StateAndReceipt { raw: String, digest: String },
}

fn canonical(mut value: Value) -> Result<String, GraphError> {
    // Version one uses Python json.dumps(sort_keys=True, ensure_ascii=True,
    // separators=(",", ":")). Preserve its bytes for non-ASCII payloads.
    value.sort_all_objects();
    let json = serde_json::to_string(&value).map_err(|_| GraphError::Contract)?;
    let mut result = String::with_capacity(json.len());
    for c in json.chars() {
        if c <= '~' {
            result.push(c);
        } else {
            for unit in c.encode_utf16(&mut [0; 2]) {
                write!(result, "\\u{unit:04x}").map_err(|_| GraphError::Contract)?;
            }
        }
    }
    Ok(result)
}

impl SqliteAuthorityWriter {
    /// Pins the existing authority identity and maximum state size. The file
    /// must already exist. Only mutation operations open it for writing.
    pub fn new(
        path: &Path,
        scope: Scope,
        store_id: String,
        max_state_bytes: usize,
    ) -> Result<Self, GraphError> {
        Ok(Self {
            authority: SqliteAuthority::new(path, scope, store_id, max_state_bytes)?,
        })
    }

    /// Revokes an existing consent at the authorized effective time. A retry
    /// with the exact original request discovers its durable result, including
    /// after a later revision. A changed operation binding is refused.
    pub fn revoke_consent(
        &self,
        expected_revision: i64,
        consent_id: &str,
        at: i64,
        operation_id: &str,
    ) -> Result<SqliteOperationReceipt, GraphError> {
        if expected_revision < 0 || at < 0 || !identifier(operation_id) || !identifier(consent_id) {
            return Err(GraphError::Contract);
        }
        self.mutate(
            "revoke",
            expected_revision,
            operation_id,
            json!({"at":at,"consent_id":consent_id}),
            |binding, state| {
                require_revision(binding, expected_revision)?;
                let consent = state
                    .memories
                    .iter()
                    .map(|m| &m.consent)
                    .chain(state.expired.iter().map(|(c, _)| c))
                    .find(|c| c.consent_id == consent_id)
                    .ok_or(GraphError::Contract)?;
                if at < consent.granted_at {
                    return Err(GraphError::Contract);
                }
                match state.revoked.iter().find(|(id, _)| id == consent_id) {
                    Some((_, prior)) if *prior == at => Ok(Change::Retain(binding.revision)),
                    Some(_) => Err(GraphError::Contract),
                    None => {
                        state.revoked.push((consent_id.to_owned(), at));
                        Ok(Change::Update)
                    }
                }
            },
        )
    }

    fn mutate(
        &self,
        kind: &str,
        expected_revision: i64,
        operation_id: &str,
        payload: Value,
        apply: impl FnOnce(&Binding, &mut Image) -> Result<Change, GraphError>,
    ) -> Result<SqliteOperationReceipt, GraphError> {
        if expected_revision < 0 || !identifier(operation_id) {
            return Err(GraphError::Contract);
        }
        let authority = &self.authority;
        let request = json!({
            "contract": "writ-recall-mutation/1", "expected_revision": expected_revision,
            "kind": kind, "operation_id": operation_id, "payload": payload,
            "scope": authority.scope, "store_id": authority.store_id,
        });
        let fingerprint = hex_digest(&Sha256::digest(canonical(request)?.as_bytes()))?;
        let unavailable = |_| GraphError::Unavailable;
        let mut db = Connection::open_with_flags(
            &authority.path,
            OpenFlags::SQLITE_OPEN_READ_WRITE
                | OpenFlags::SQLITE_OPEN_NO_MUTEX
                | OpenFlags::SQLITE_OPEN_NOFOLLOW,
        )
        .map_err(unavailable)?;
        db.pragma_update(None, "trusted_schema", false)
            .map_err(unavailable)?;
        db.pragma_update(None, "synchronous", "FULL")
            .map_err(unavailable)?;
        db.pragma_update(None, "secure_delete", true)
            .map_err(unavailable)?;
        let tx = db
            .transaction_with_behavior(TransactionBehavior::Immediate)
            .map_err(unavailable)?;
        tx.execute_batch(
            "CREATE TABLE IF NOT EXISTS main.recall_operation (
            id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL,
            committed_revision INTEGER NOT NULL CHECK (committed_revision >= 0)) STRICT",
        )
        .map_err(unavailable)?;

        let valid_schema: bool = tx.query_row(
            "SELECT (SELECT count(*) FROM pragma_table_list WHERE schema='main' AND type='table' AND strict=1 AND name IN ('recall_state','recall_operation'))=2
             AND NOT EXISTS (SELECT 1 FROM main.sqlite_schema WHERE type='trigger' AND tbl_name IN ('recall_state','recall_operation'))",
            [], |row| row.get(0)).map_err(unavailable)?;
        if !valid_schema {
            return Err(GraphError::Unavailable);
        }

        let (binding, journal) = authority.verified_row(&tx, |tx, index, raw, _| {
            let mut binding = index.binding.clone();
            if let Some(receipt) = load_receipt(tx, &binding, operation_id)? {
                if receipt.fingerprint != fingerprint {
                    return Err(GraphError::Unavailable);
                }
                return Ok((receipt.binding, JournalUpdate::Replay));
            }
            let mut state: Image =
                serde_json::from_str(raw).map_err(|_| GraphError::Unavailable)?;
            let changed = match apply(&binding, &mut state)? {
                Change::Retain(revision) => {
                    binding.revision = revision;
                    JournalUpdate::ReceiptOnly
                }
                Change::Update => {
                    binding.revision = binding
                        .revision
                        .checked_add(1)
                        .ok_or(GraphError::Unavailable)?;
                    state.deleted.sort_unstable();
                    state.deleted_consents.sort_unstable();
                    let raw =
                        canonical(serde_json::to_value(state).map_err(|_| GraphError::Contract)?)?;
                    if raw.len() as u64 > authority.max_state_bytes as u64 {
                        return Err(GraphError::Unavailable);
                    }
                    let digest = hex_digest(&state_digest(&binding, &raw)?)?;
                    // Apply all read-side content, consent, topology and cleanup checks
                    // before making the image or its operation receipt visible.
                    let next: State =
                        serde_json::from_str(&raw).map_err(|_| GraphError::Contract)?;
                    next.index(binding.clone(), &digest, &raw)
                        .map_err(|_| GraphError::Contract)?;
                    JournalUpdate::StateAndReceipt { raw, digest }
                }
            };
            Ok((binding, changed))
        })?;
        if !matches!(journal, JournalUpdate::Replay) {
            if let JournalUpdate::StateAndReceipt { raw, digest } = journal {
                let count = tx
                    .execute(
                        "UPDATE main.recall_state SET revision=?1,state=?2,state_sha256=?3
                    WHERE row_id=1 AND revision=?4 AND tenant=?5 AND project=?6 AND store_id=?7",
                        params![
                            binding.revision,
                            raw,
                            digest,
                            binding.revision - 1,
                            binding.scope.tenant,
                            binding.scope.project,
                            binding.store_id
                        ],
                    )
                    .map_err(unavailable)?;
                if count != 1 {
                    return Err(GraphError::Unavailable);
                }
            }
            let count = tx.execute("INSERT INTO main.recall_operation (id,fingerprint,committed_revision) VALUES (?1,?2,?3)",
                params![operation_id,fingerprint,binding.revision]).map_err(unavailable)?;
            if count != 1 {
                return Err(GraphError::Unavailable);
            }
        }
        tx.commit().map_err(unavailable)?;
        Ok(SqliteOperationReceipt {
            binding,
            fingerprint,
            operation_id: operation_id.into(),
        })
    }
}

fn require_revision(binding: &Binding, expected: i64) -> Result<(), GraphError> {
    if binding.revision != expected {
        return Err(GraphError::Unavailable);
    }
    Ok(())
}

impl SqliteAuthorityWriter {
    /// Reconciles version-one memory and edge arrays in one transaction. The
    /// accepted JSON object has exactly the fields `memories` and `edges`.
    /// Content hashes, endpoint revisions, consent and scope are rechecked
    /// before publication. Operation fingerprints exclude payload text.
    pub fn reconcile(
        &self,
        expected_revision: i64,
        batch_json: &str,
        operation_id: &str,
    ) -> Result<SqliteOperationReceipt, GraphError> {
        if batch_json.len() as u64 > self.authority.max_state_bytes as u64 {
            return Err(GraphError::Contract);
        }
        let mut batch: Batch =
            serde_json::from_str(batch_json).map_err(|_| GraphError::Contract)?;
        for memory in &batch.memories {
            if memory.consent.scope != self.authority.scope
                || memory.text.is_empty()
                || !super::matches_digest(
                    &Sha256::digest(memory.text.as_bytes()),
                    &memory.consent.content_sha256,
                )
            {
                return Err(GraphError::Contract);
            }
        }
        if batch
            .edges
            .iter()
            .any(|edge| edge.scope != self.authority.scope)
        {
            return Err(GraphError::Contract);
        }
        let commitments: Vec<_> = batch
            .memories
            .iter()
            .map(|m| json!({"consent":m.consent,"retained_until":m.retained_until}))
            .collect();
        let payload = json!({"memories":commitments,"edges":batch.edges});
        // Request order is fingerprinted. Apply memories in lineage order, as
        // the reference writer does even when several revisions arrive together.
        batch.memories.sort_by(|a, b| {
            (&a.consent.memory_id, a.consent.revision)
                .cmp(&(&b.consent.memory_id, b.consent.revision))
        });
        self.mutate(
            "reconcile",
            expected_revision,
            operation_id,
            payload,
            |binding, state| {
                require_revision(binding, expected_revision)?;
                let old_count = state.memories.len();
                let mut present: HashMap<_, _> = state
                    .memories
                    .iter()
                    .enumerate()
                    .map(|(i, m)| ((m.consent.memory_id.clone(), m.consent.revision), i))
                    .collect();
                let expired: HashMap<_, _> = state
                    .expired
                    .iter()
                    .map(|record| ((record.0.memory_id.as_str(), record.0.revision), record))
                    .collect();
                for memory in batch.memories {
                    let c = &memory.consent;
                    if let Some((prior, until)) = expired.get(&(c.memory_id.as_str(), c.revision)) {
                        if prior != c || *until != memory.retained_until {
                            return Err(GraphError::Contract);
                        }
                    } else if let Some(i) = present.get(&(c.memory_id.clone(), c.revision)) {
                        if state.memories[*i] != memory {
                            return Err(GraphError::Contract);
                        }
                    } else {
                        present.insert((c.memory_id.clone(), c.revision), state.memories.len());
                        state.memories.push(memory);
                    }
                }
                let old_edges = state.edges.len();
                if !batch.edges.is_empty() {
                    let mut origins = HashMap::new();
                    let mut groups: Vec<Vec<StoredEdge>> = Vec::new();
                    for edge in std::mem::take(&mut state.edges)
                        .into_iter()
                        .chain(batch.edges)
                    {
                        let group = origins
                            .entry((edge.origin.clone(), edge.origin_revision))
                            .or_insert_with(|| {
                                groups.push(Vec::new());
                                groups.len() - 1
                            });
                        groups[*group].push(edge);
                    }
                    for mut edges in groups {
                        edges.sort_by(|a, b| edge_order(a).cmp(&edge_order(b)));
                        edges.dedup();
                        state.edges.extend(edges);
                    }
                }
                Ok(
                    if old_count == state.memories.len() && old_edges == state.edges.len() {
                        Change::Retain(binding.revision)
                    } else {
                        Change::Update
                    },
                )
            },
        )
    }

    /// Computes exact scoped retention impact from one verified revision.
    pub fn preview_retention(&self, at: i64) -> Result<SqliteCleanupPlan, GraphError> {
        self.preview(|binding, mut state| {
            let report = purge(&mut state, at)?;
            Ok(CleanupPlan::Retention {
                scope: binding.scope.clone(),
                store_id: binding.store_id.clone(),
                revision: binding.revision,
                at,
                report,
            })
        })
    }

    /// Verifies that the lineage exists or has already been tombstoned and
    /// binds the deletion preview to the current authority revision.
    pub fn preview_deletion(&self, memory_id: &str) -> Result<SqliteCleanupPlan, GraphError> {
        self.preview(|binding, state| {
            if !identifier(memory_id) || !known_lineage(&state, memory_id) {
                return Err(GraphError::Contract);
            }
            Ok(CleanupPlan::Deletion {
                scope: binding.scope.clone(),
                store_id: binding.store_id.clone(),
                revision: binding.revision,
                memory_id: memory_id.into(),
            })
        })
    }

    fn preview(
        &self,
        plan: impl FnOnce(&Binding, Image) -> Result<CleanupPlan, GraphError>,
    ) -> Result<SqliteCleanupPlan, GraphError> {
        self.authority
            .with_verified_state(&self.authority.scope, 0, |_, index, raw, _| {
                let image = serde_json::from_str(raw).map_err(|_| GraphError::Unavailable)?;
                plan(&index.binding, image).map(SqliteCleanupPlan)
            })
    }

    /// Applies the exact preview, atomically retaining the cleanup receipt
    /// and retry identity. A successful deletion here covers this authority.
    pub fn apply_cleanup(
        &self,
        plan: &SqliteCleanupPlan,
        operation_id: &str,
    ) -> Result<SqliteOperationReceipt, GraphError> {
        let (kind, scope, store, revision) = match &plan.0 {
            CleanupPlan::Retention {
                scope,
                store_id,
                revision,
                ..
            } => ("retain", scope, store_id, *revision),
            CleanupPlan::Deletion {
                scope,
                store_id,
                revision,
                ..
            } => ("delete", scope, store_id, *revision),
        };
        if scope != &self.authority.scope || store != &self.authority.store_id {
            return Err(GraphError::Contract);
        }
        self.mutate(
            kind,
            revision,
            operation_id,
            json!(plan),
            |binding, state| {
                if let Some(prior) = state.receipts.iter().find(|receipt| receipt.plan == plan.0) {
                    return Ok(Change::Retain(prior.committed_revision));
                }
                require_revision(binding, revision)?;
                match &plan.0 {
                    CleanupPlan::Retention { at, report, .. } => {
                        if &purge(state, *at)? != report {
                            return Err(GraphError::Contract);
                        }
                    }
                    CleanupPlan::Deletion { memory_id, .. } => delete_lineage(state, memory_id)?,
                }
                state.receipts.push(CleanupReceipt {
                    plan: plan.0.clone(),
                    committed_revision: revision.checked_add(1).ok_or(GraphError::Unavailable)?,
                });
                Ok(Change::Update)
            },
        )
    }
}

fn edge_order(edge: &StoredEdge) -> (&str, i64, crate::Relation, &str, &str, i64) {
    (
        &edge.target,
        edge.target_revision,
        edge.relation,
        &edge.evidence.source_id,
        &edge.evidence.evidence_sha256,
        edge.evidence.observed_at,
    )
}

fn remove_orphan_edges(state: &mut Image) -> usize {
    let retained: HashSet<_> = state
        .memories
        .iter()
        .map(|m| (m.consent.memory_id.as_str(), m.consent.revision))
        .collect();
    let before = state.edges.len();
    state.edges.retain(|edge| {
        retained.contains(&(edge.origin.as_str(), edge.origin_revision))
            && retained.contains(&(edge.target.as_str(), edge.target_revision))
    });
    before - state.edges.len()
}

fn purge(state: &mut Image, at: i64) -> Result<RetentionReport, GraphError> {
    if at < state.purged_through {
        return Err(GraphError::Contract);
    }
    let before = state.memories.len();
    for m in std::mem::take(&mut state.memories) {
        if m.retained_until <= at {
            state.expired.push((m.consent, m.retained_until));
        } else {
            state.memories.push(m);
        }
    }
    state.purged_through = at;
    Ok(RetentionReport {
        removed_revisions: (before - state.memories.len()) as u64,
        removed_edges: remove_orphan_edges(state) as u64,
    })
}

fn known_lineage(state: &Image, id: &str) -> bool {
    state.memories.iter().any(|m| m.consent.memory_id == id)
        || state.expired.iter().any(|(c, _)| c.memory_id == id)
        || state.deleted.iter().any(|deleted| deleted == id)
}

fn delete_lineage(state: &mut Image, id: &str) -> Result<(), GraphError> {
    if !identifier(id) || !known_lineage(state, id) {
        return Err(GraphError::Contract);
    }
    let removed: HashSet<_> = state
        .memories
        .iter()
        .map(|m| &m.consent)
        .chain(state.expired.iter().map(|(c, _)| c))
        .filter(|c| c.memory_id == id)
        .map(|c| c.consent_id.clone())
        .collect();
    state.memories.retain(|m| m.consent.memory_id != id);
    state.expired.retain(|(c, _)| c.memory_id != id);
    state.revoked.retain(|(name, _)| !removed.contains(name));
    state.deleted_consents.extend(removed);
    state.deleted_consents.sort_unstable();
    if !state.deleted.iter().any(|name| name == id) {
        state.deleted.push(id.into());
        state.deleted.sort_unstable();
    }
    remove_orphan_edges(state);
    Ok(())
}
