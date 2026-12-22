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

#[path = "sqlite_capture.rs"]
mod capture;
#[path = "sqlite_correction.rs"]
mod correction;
#[path = "sqlite_removal.rs"]
mod removal;
pub(super) use capture::{record_references, CaptureEvent};
pub(super) use correction::CorrectionEvent;
pub use correction::{ConsentedMemory, CorrectionEvidence, CorrectionRequest};
pub(super) use removal::{pending_removals, RemovalEvent};
pub use removal::{RemovalRequest, RemovalStep};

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
    receipt_only: bool,
    session_note_limit_seconds: Option<i64>,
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
            receipt_only: false,
            session_note_limit_seconds: None,
        })
    }

    /// Configure the maximum lifetime that the consent importer may admit for session notes.
    /// Omit this setting to refuse new notes while preserving reads, withdrawals and erasure.
    pub fn with_session_note_limit(mut self, seconds: std::num::NonZeroU32) -> Self {
        self.session_note_limit_seconds = Some(i64::from(seconds.get()));
        self
    }

    fn check_session_retention(&self, record: &ImportMemory) -> Result<(), GraphError> {
        let consent = &record.consent;
        if consent.record_kind == Some(super::RecordKind::SessionNote) {
            let limit = self
                .session_note_limit_seconds
                .ok_or(GraphError::Contract)?;
            if consent.expires_at > consent.evidence.observed_at.saturating_add(limit) {
                return Err(GraphError::Contract);
            }
        }
        Ok(())
    }

    /// Restrict steward requests to their original actor-bound operation receipt.
    /// This mode opens only a read transaction and cannot create a journal or state.
    pub fn matching_receipts_only(mut self) -> Self {
        self.receipt_only = true;
        self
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
            None,
            |_, binding, state| {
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
        before_commit: Option<&dyn Fn() -> Result<(), GraphError>>,
        apply: impl FnOnce(&Connection, &Binding, &mut Image) -> Result<Change, GraphError>,
    ) -> Result<SqliteOperationReceipt, GraphError> {
        if expected_revision < 0 || !identifier(operation_id) {
            return Err(GraphError::Contract);
        }
        let authority = &self.authority;
        let fingerprint = request_fingerprint(
            &authority.scope,
            &authority.store_id,
            kind,
            expected_revision,
            operation_id,
            payload,
        )?;
        if self.receipt_only {
            let check = before_commit.ok_or(GraphError::Unauthorized)?;
            check()?;
            let committed = authority
                .read_operation_receipt(operation_id)?
                .filter(|row| row.fingerprint == fingerprint)
                .ok_or(GraphError::Unauthorized)?;
            check()?;
            return Ok(committed);
        }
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
        let lock = if before_commit.is_some() {
            db.busy_timeout(std::time::Duration::from_millis(200))
                .map_err(unavailable)?;
            TransactionBehavior::Exclusive
        } else {
            TransactionBehavior::Immediate
        };
        let tx = db.transaction_with_behavior(lock).map_err(unavailable)?;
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
                    return Err(if before_commit.is_some() {
                        GraphError::IdempotencyConflict
                    } else {
                        GraphError::Unavailable
                    });
                }
                return Ok((receipt.binding, JournalUpdate::Replay));
            }
            let mut state: Image =
                serde_json::from_str(raw).map_err(|_| GraphError::Unavailable)?;
            let changed = match apply(tx, &binding, &mut state)? {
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
                    // Legacy readers require "memories". The first visibility change
                    // switches the wire shape so they refuse instead of showing archived content.
                    let reviewed = !state.source_reviews.is_empty();
                    let managed = !state.visibility_history.is_empty();
                    let removal = !state.removal_history.is_empty();
                    let captured = !state.capture_history.is_empty();
                    let corrected = !state.correction_history.is_empty();
                    let mut value =
                        serde_json::to_value(state).map_err(|_| GraphError::Contract)?;
                    if managed || removal || corrected || captured || reviewed {
                        let object = value.as_object_mut().ok_or(GraphError::Contract)?;
                        let records = object.remove("memories").ok_or(GraphError::Contract)?;
                        object.insert(
                            if reviewed {
                                "review_records".into()
                            } else if captured {
                                "capture_records".into()
                            } else if corrected {
                                "correction_records".into()
                            } else if removal {
                                "lifecycle_records".into()
                            } else {
                                "managed_records".into()
                            },
                            records,
                        );
                    }
                    let raw = canonical(value)?;
                    if raw.len() as u64 > authority.max_state_bytes as u64 {
                        return Err(GraphError::Unavailable);
                    }
                    let digest = hex_digest(&state_digest(&binding, &raw)?)?;
                    // Apply all read-side content, consent, topology and cleanup checks
                    // before making the image or its operation receipt visible.
                    let next: State =
                        serde_json::from_str(&raw).map_err(|_| GraphError::Contract)?;
                    next.index(binding.clone(), &digest, &raw, false)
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
        if let Some(authorize) = before_commit {
            authorize()?;
        }
        tx.commit().map_err(unavailable)?;
        Ok(SqliteOperationReceipt {
            binding,
            fingerprint,
            operation_id: operation_id.into(),
        })
    }
}

/// Authority and predecessor binding carried from a correction preview.
pub struct HeadBinding<'a> {
    /// Expected authority revision.
    pub expected_revision: i64,
    /// Expected predecessor revision.
    pub head_revision: i64,
    /// Expected predecessor evidence digest.
    pub evidence_sha256: &'a str,
}

fn request_fingerprint(
    scope: &Scope,
    store_id: &str,
    kind: &str,
    expected_revision: i64,
    operation_id: &str,
    payload: Value,
) -> Result<String, GraphError> {
    let request = json!({"contract":"writ-recall-mutation/1","expected_revision":expected_revision,"kind":kind,
                       "operation_id":operation_id,"payload":payload,"scope":scope,"store_id":store_id});
    hex_digest(&Sha256::digest(canonical(request)?.as_bytes()))
}

/// A service-authorized archive or restore of an exact authoritative head.
pub struct VisibilityRequest<'a> {
    /// Scoped memory lineage identifier.
    pub memory_id: &'a str,
    /// Revision of the authority used for the preview.
    pub expected_revision: i64,
    /// Head revision the operator inspected.
    pub head_revision: i64,
    /// Evidence binding shown in the preview.
    pub evidence_sha256: &'a str,
    /// True to archive, false to restore.
    pub archived: bool,
}

impl SqliteAuthorityWriter {
    /// Returns source and consent information for an exact visibility transition.
    pub fn preview_visibility(
        &self,
        id: &str,
        archived: bool,
        now: i64,
    ) -> Result<Value, GraphError> {
        if !identifier(id) {
            return Err(GraphError::Contract);
        }
        self.authority.with_verified_state(&self.authority.scope, now, |_, index, raw, _| {
            let state: Image = serde_json::from_str(raw).map_err(|_| GraphError::Unavailable)?;
            let (head, _) = eligible_head(&state, id, archived, now)?;
            Ok(json!({"memory_id": id, "expected_revision": index.binding.revision,
                "head_revision": head.consent.revision, "evidence_sha256": head.consent.evidence.evidence_sha256,
                "source_id": head.consent.evidence.source_id, "archived": archived,
                "consent_id": head.consent.consent_id, "retained_until": head.retained_until}))
        })
    }

    /// Commit one visibility change with the service's pinned identity/clock guard.
    /// The caller retains the guard until this method returns. The closure must
    /// return the current authenticated time or refuse a no-longer-valid session.
    pub fn set_visibility(
        &self,
        request: &VisibilityRequest<'_>,
        actor: &str,
        operation_id: &str,
        current_time: &dyn Fn() -> Result<i64, GraphError>,
    ) -> Result<SqliteOperationReceipt, GraphError> {
        if !identifier(request.memory_id)
            || !super::valid_actor(actor)
            || request.head_revision <= 0
            || !request
                .evidence_sha256
                .strip_prefix("sha256:")
                .is_some_and(digest_valid)
        {
            return Err(GraphError::Contract);
        }
        let interval = std::cell::Cell::new(None);
        let check = || {
            let at = current_time()?;
            if at < 0
                || interval
                    .get()
                    .is_some_and(|(start, end)| at < start || at >= end)
            {
                return Err(GraphError::Unauthorized);
            }
            Ok(())
        };
        let kind = if request.archived {
            "archive"
        } else {
            "restore_visibility"
        };
        self.mutate(kind, request.expected_revision, operation_id,
            json!({"actor":actor,"memory_id":request.memory_id,"head_revision":request.head_revision,
                   "evidence_sha256":request.evidence_sha256}), Some(&check), |_, binding, state| {
            if binding.revision != request.expected_revision { return Err(GraphError::RevisionConflict); }
            let at = current_time()?;
            let (head, end) = eligible_head(state, request.memory_id, request.archived, at)?;
            if head.consent.revision != request.head_revision
                || head.consent.evidence.evidence_sha256 != request.evidence_sha256 {
                return Err(GraphError::RevisionConflict);
            }
            interval.set(Some((at, end)));
            state.visibility_history.push(super::VisibilityChange {
                memory_id: request.memory_id.to_owned(), head_revision: request.head_revision,
                archived: request.archived, actor: actor.to_owned(), at,
                committed_revision: binding.revision.checked_add(1).ok_or(GraphError::Unavailable)?,
                operation_id: operation_id.to_owned(),
            });
            Ok(Change::Update)
        })
    }
}

fn eligible_head<'a>(
    state: &'a Image,
    id: &str,
    archived: bool,
    now: i64,
) -> Result<(&'a ImportMemory, i64), GraphError> {
    if pending_removals(&state.removal_history, i64::MAX)?.contains_key(id) {
        return Err(GraphError::Contract);
    }
    let old = state
        .visibility_history
        .iter()
        .rev()
        .find(|change| change.memory_id == id);
    if old.is_some_and(|change| change.archived) == archived {
        return Err(GraphError::Contract);
    }
    let head = state
        .memories
        .iter()
        .filter(|m| m.consent.memory_id == id)
        .max_by_key(|m| m.consent.revision)
        .ok_or(GraphError::Unavailable)?;
    let consent = &head.consent;
    if state
        .expired
        .iter()
        .any(|(c, _)| c.memory_id == id && c.revision >= consent.revision)
    {
        return Err(GraphError::Unavailable);
    }
    let start = consent.granted_at.max(consent.evidence.observed_at);
    let end = state
        .revoked
        .iter()
        .find(|(key, _)| key == &consent.consent_id)
        .map(|(_, at)| *at)
        .unwrap_or(i64::MAX)
        .min(consent.expires_at)
        .min(head.retained_until);
    if !(start..end).contains(&now) {
        return Err(GraphError::Unavailable);
    }
    Ok((head, end))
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
            if memory.consent.record_kind.is_some()
                || memory.consent.scope != self.authority.scope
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
            None,
            |_, binding, state| {
                require_revision(binding, expected_revision)?;
                let pending = pending_removals(&state.removal_history, binding.revision)?;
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
                        if pending.contains_key(c.memory_id.as_str())
                            || c.expires_at.min(memory.retained_until) <= state.purged_through
                        {
                            return Err(GraphError::Contract);
                        }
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
            None,
            |_, binding, state| {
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
                    CleanupPlan::Deletion { memory_id, .. } => {
                        if pending_removals(&state.removal_history, binding.revision)?
                            .contains_key(memory_id.as_str())
                        {
                            return Err(GraphError::Contract);
                        }
                        delete_lineage(state, memory_id)?;
                    }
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
    let withdrawn: HashSet<_> = state
        .revoked
        .iter()
        .filter(|(_, cutoff)| *cutoff <= at)
        .map(|(id, _)| id.as_str())
        .collect();
    for m in std::mem::take(&mut state.memories) {
        if m.retained_until.min(m.consent.expires_at) <= at
            || withdrawn.contains(m.consent.consent_id.as_str())
        {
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
