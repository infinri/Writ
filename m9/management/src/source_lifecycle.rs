//! Scoped source visibility and explicit reindex jobs.
use crate::imports::{database, digest, empty, integer, private_directory, take_text};
use evidence_catalog::{DurableCatalog, ReadLimits, ReadPin, Scope as CatalogScope, SourceWindows};
use rusqlite::{
    params, Connection, OpenFlags, OptionalExtension, Transaction, TransactionBehavior,
};
use std::{
    fs,
    os::unix::fs::{DirBuilderExt, OpenOptionsExt},
    path::PathBuf,
    time::Duration,
};
use writ_kernel::{
    ids,
    json::{self, Digest, Map, Value},
};
use writ_policy_management_lab::{
    knowledge::{LifecycleBoundary, SourceRequest},
    Error, PinnedPrincipal, Realm, Result, Role, Scope,
};

#[path = "source_decision_archive.rs"]
mod source_decision_archive;
#[path = "source_deletion.rs"]
mod source_deletion;
#[path = "source_purge.rs"]
mod source_purge;

#[path = "source_impact.rs"]
mod source_impact;
pub use source_impact::ImpactGraph;

pub fn local_time(guard: &dyn PinnedPrincipal) -> Result<i64> {
    crate::recall::now(guard).map_err(crate::recall::map)
}

pub struct LifecycleOwner {
    pub source_time: fn(&dyn PinnedPrincipal) -> Result<i64>,
    pub impact_graph: Option<ImpactGraph>,
    pub policy: PathBuf,
    pub catalog: Option<PathBuf>,
    pub stages: Option<PathBuf>,
}
fn scope_value(scope: &Scope) -> Value {
    json::obj([
        ("tenant", json::s(&scope.tenant)),
        ("project", json::s(&scope.project)),
    ])
}

fn identity(tx: &Transaction<'_>, scope: &Scope, reference: &str) -> Result<(String, String)> {
    if let Some(job) = reference
        .strip_prefix("import/")
        .filter(|id| ids::is_digest(id))
    {
        let current: Option<(String, String)> = tx
            .query_row(
                "SELECT coalesce(v.source_kind,'import'),j.source FROM knowledge_import_jobs j
                LEFT JOIN knowledge_refresh_roots v USING(job)
                WHERE j.tenant=? AND j.project=? AND j.job=? AND j.state='indexed'",
                params![scope.tenant, scope.project, job],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )
            .optional()
            .map_err(database)?;
        if let Some(current) = current {
            return Ok(current);
        }
    }
    let known: bool = tx
        .query_row(
            "SELECT EXISTS(SELECT 1
        FROM knowledge_sources
        WHERE tenant=?1 AND project=?2 AND source_ref=?3)
        OR EXISTS(SELECT 1
        FROM knowledge_source_events
        WHERE tenant=?1 AND project=?2 AND source_kind='legacy' AND source=?3)",
            params![scope.tenant, scope.project, reference],
            |r| r.get(0),
        )
        .map_err(database)?;
    if known {
        Ok(("legacy".into(), reference.into()))
    } else {
        Err(Error::NotFound)
    }
}

struct Publication {
    policy: String,
    revision: i64,
    digest: String,
    generation: i64,
}
fn publication(tx: &Transaction<'_>, scope: &Scope) -> Result<Publication> {
    tx.query_row(
        "SELECT policy_digest,checkpoint_revision,checkpoint_digest,generation
        FROM knowledge_publications
        WHERE tenant=? AND project=?",
        params![scope.tenant, scope.project],
        |r| {
            Ok(Publication {
                policy: r.get(0)?,
                revision: r.get(1)?,
                digest: r.get(2)?,
                generation: r.get(3)?,
            })
        },
    )
    .optional()
    .map_err(database)?
    .ok_or(Error::NotFound)
}
fn request_digest(scope: &Scope, subject: &str, op: &str, fields: &Map) -> Digest {
    Digest::of_bytes(
        json::obj([
            ("scope", scope_value(scope)),
            ("subject", json::s(subject)),
            ("operation", json::s(op)),
            ("fields", Value::Obj(fields.clone())),
        ])
        .to_json_text()
        .as_bytes(),
    )
}

struct Reindex {
    state: String,
    revision: i64,
    source: String,
    pin: Publication,
    result: Option<String>,
}
fn job(tx: &Transaction<'_>, scope: &Scope, subject: &str, id: &str) -> Result<Reindex> {
    tx.query_row(
        "SELECT state,revision,source_ref,policy_digest,base_revision,base_digest,
                base_generation,result FROM knowledge_reindex_jobs
         WHERE tenant=? AND project=? AND subject=? AND job=?",
        params![scope.tenant, scope.project, subject, id],
        |row| {
            Ok(Reindex {
                state: row.get(0)?,
                revision: row.get(1)?,
                source: row.get(2)?,
                pin: Publication {
                    policy: row.get(3)?,
                    revision: row.get(4)?,
                    digest: row.get(5)?,
                    generation: row.get(6)?,
                },
                result: row.get(7)?,
            })
        },
    )
    .optional()
    .map_err(database)?
    .ok_or(Error::NotFound)
}
fn status(scope: &Scope, id: &str, j: &Reindex) -> Result<Value> {
    Ok(json::obj([
        ("advisory", Value::Bool(true)),
        ("scope", scope_value(scope)),
        ("job", json::s(id)),
        ("source_ref", json::s(&j.source)),
        ("state", json::s(&j.state)),
        ("revision", Value::Int(j.revision)),
        (
            "result",
            j.result
                .as_ref()
                .map(|v| json::parse(v.as_bytes()))
                .transpose()
                .map_err(|_| Error::Unavailable)?
                .unwrap_or(Value::Null),
        ),
    ]))
}

impl LifecycleOwner {
    fn open(&self, read_only: bool) -> Result<Connection> {
        if !self.policy.is_absolute() {
            return Err(Error::Unavailable);
        }
        let access = if read_only {
            OpenFlags::SQLITE_OPEN_READ_ONLY
        } else {
            OpenFlags::SQLITE_OPEN_READ_WRITE
        };
        let db =
            Connection::open_with_flags(&self.policy, access | OpenFlags::SQLITE_OPEN_NOFOLLOW)
                .map_err(database)?;
        db.busy_timeout(Duration::from_millis(500))
            .map_err(database)?;
        db.execute_batch(
            "PRAGMA trusted_schema=OFF; PRAGMA synchronous=FULL; PRAGMA foreign_keys=ON",
        )
        .map_err(database)?;
        let (app, version, mode): (i64, i64, String) = db
            .query_row(
                "SELECT application_id,user_version,journal_mode
            FROM pragma_application_id,pragma_user_version,pragma_journal_mode",
                [],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
            )
            .map_err(database)?;
        if app != 1464553521
            || !matches!(version, 3..=5)
            || !matches!(mode.as_str(), "delete" | "truncate" | "persist")
        {
            return Err(Error::Unavailable);
        }
        Ok(db)
    }

    fn build(
        &self,
        scope: &Scope,
        id: &str,
        pin: &Publication,
        windows: &SourceWindows,
    ) -> Result<Value> {
        let root = self.stages.as_deref().ok_or(Error::Unavailable)?;
        private_directory(root)?;
        let dir = root.join(&id[7..]);
        match fs::DirBuilder::new().mode(0o700).create(&dir) {
            Ok(()) => {}
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => {}
            Err(_) => return Err(Error::Unavailable),
        }
        private_directory(&dir)?;
        let catalog = self
            .catalog
            .as_deref()
            .filter(|p| p.is_absolute())
            .ok_or(Error::Unavailable)?;
        let scope = CatalogScope {
            tenant: &scope.tenant,
            project: &scope.project,
        };
        let base = ReadPin {
            scope,
            checkpoint_revision: pin.revision.try_into().map_err(|_| Error::Unavailable)?,
            checkpoint_digest: pin.digest.as_str(),
            generation: pin.generation.try_into().map_err(|_| Error::Unavailable)?,
        };
        let (revision, digest, generation) =
            DurableCatalog::prepare_import(&dir, scope, Some((catalog, base)), Vec::new(), 0)
                .map_err(|_| Error::Unavailable)?;
        let (documents, postings) = DurableCatalog::with_selected_reader(
            &dir,
            ReadPin {
                scope,
                checkpoint_revision: revision,
                checkpoint_digest: &digest,
                generation,
            },
            ReadLimits {
                max_postings: 500_000,
                max_matches: 50,
                context_bytes: 65536,
            },
            Some(windows),
            |reader| reader.index_size(),
        )
        .map_err(|_| Error::Unavailable)?;
        fs::File::open(root)
            .and_then(|f| f.sync_all())
            .map_err(|_| Error::Unavailable)?;
        Ok(json::obj([
            ("slot", json::s(&id[7..])),
            ("checkpoint_revision", json::s(&revision.to_string())),
            ("checkpoint_digest", json::s(digest.as_str())),
            ("generation", json::s(&generation.to_string())),
            ("documents", Value::Int(documents as i64)),
            ("postings", Value::Int(postings as i64)),
            ("admitted", Value::Bool(false)),
        ]))
    }

    fn job_action(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        req: SourceRequest,
    ) -> Result<Value> {
        let actor = &guard.principal().subject;
        let mut db = self.open(false)?;
        let mut fields = req.fields;
        let binding = request_digest(scope, actor, &req.operation, &fields);
        let id = digest(&mut fields, "job")?;
        let tx = db
            .transaction_with_behavior(TransactionBehavior::Immediate)
            .map_err(database)?;
        let current = job(&tx, scope, actor, &id)?;
        if req.operation == "knowledge.reindex.status" {
            empty(&fields)?;
            return status(scope, &id, &current);
        }
        let expected = integer(&mut fields, "expected_revision", json::MAX_SAFE_INTEGER - 1)?;
        let key = take_text(&mut fields, "idempotency_key", 64)?;
        empty(&fields)?;
        let cancel = req.operation == "knowledge.reindex.cancel";
        // The run binding persists across 'building' and its single retry path.
        let prior: Option<String> = tx
            .query_row(
                "SELECT request_digest
            FROM knowledge_reindex_events
            WHERE job=? AND request_key=? LIMIT 1",
                params![id, key],
                |r| r.get(0),
            )
            .optional()
            .map_err(database)?;
        if let Some(digest) = &prior {
            if digest != binding.as_str() {
                return Err(Error::IdempotencyConflict);
            }
            if current.state == "indexed" && !cancel {
                return status(scope, &id, &current);
            }
            if current.state == "cancelled" && !cancel {
                return Err(Error::RevisionConflict);
            }
        } else if current.revision != expected
            || !(current.state == "queued" || cancel && current.state == "building")
        {
            return Err(Error::RevisionConflict);
        }
        if req.preview {
            return Ok(json::obj([
                ("preview", Value::Bool(true)),
                ("scope", scope_value(scope)),
                ("source", json::s(&current.source)),
                (
                    "action",
                    json::s(if cancel {
                        "cancel-reindex"
                    } else {
                        "run-reindex"
                    }),
                ),
                ("revision", Value::Int(current.revision)),
            ]));
        }
        let transition = |tx: &Transaction<'_>,
                          state: &str,
                          revision: i64,
                          result: Option<String>|
         -> Result<()> {
            tx.execute(
                "UPDATE knowledge_reindex_jobs SET state=?,revision=?,result=? WHERE job=?",
                params![state, revision, result, id],
            )
            .map_err(database)?;
            tx.execute("INSERT INTO knowledge_reindex_events(job,revision,subject,operation,at,request_digest,request_key)
                VALUES(?,?,?,?,unixepoch(),?,?)",
                params![id,revision,actor,state,binding.as_str(),key]).map_err(database)?;
            Ok(())
        };
        if prior.is_none() {
            transition(
                &tx,
                if cancel { "cancelled" } else { "building" },
                current.revision + 1,
                None,
            )?;
        }
        if !guard.still_valid() {
            return Err(Error::Unauthorized);
        }
        tx.commit().map_err(database)?;
        let root = self.stages.as_deref().ok_or(Error::Unavailable)?;
        private_directory(root)?;
        // Serialize filesystem cleanup with a restarted or concurrent builder.
        // Keep this tiny stable lock identity even when a cancelled stage is removed.
        let lock = fs::OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .mode(0o600)
            .open(root.join(format!("{}.worker", &id[7..])))
            .map_err(|_| Error::Unavailable)?;
        lock.lock().map_err(|_| Error::Unavailable)?;
        let tx = db.transaction().map_err(database)?;
        let latest = job(&tx, scope, actor, &id)?;
        if latest.state == "cancelled" {
            let dir = root.join(&id[7..]);
            if dir.try_exists().map_err(|_| Error::Unavailable)? {
                private_directory(&dir)?;
                for name in ["catalog.checkpoint", "catalog.staging", "catalog.lock"] {
                    match fs::remove_file(dir.join(name)) {
                        Ok(()) => {}
                        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
                        Err(_) => return Err(Error::Unavailable),
                    }
                }
                fs::remove_dir(&dir)
                    .and_then(|_| fs::File::open(root)?.sync_all())
                    .map_err(|_| Error::Unavailable)?;
            }
            return if cancel {
                status(scope, &id, &latest)
            } else {
                Err(Error::RevisionConflict)
            };
        }
        if latest.state == "indexed" {
            return status(scope, &id, &latest);
        }
        let mut windows = SourceWindows::default();
        {
            let mut select = tx
                .prepare(
                    "SELECT source_ref,observed_from,observed_through
                FROM knowledge_reindex_windows
                WHERE job=?
                ORDER BY source_ref",
                )
                .map_err(database)?;
            let mut rows = select.query([&id]).map_err(database)?;
            while let Some(row) = rows.next().map_err(database)? {
                let source: String = row.get(0).map_err(database)?;
                let first: i64 = row.get(1).map_err(database)?;
                let last: i64 = row.get(2).map_err(database)?;
                windows
                    .insert(
                        &source,
                        first.try_into().map_err(|_| Error::Unavailable)?,
                        last.try_into().map_err(|_| Error::Unavailable)?,
                    )
                    .map_err(|_| Error::Unavailable)?;
            }
        }
        tx.commit().map_err(database)?;
        if !cancel {
            let built = self.build(scope, &id, &current.pin, &windows)?;
            let tx = db
                .transaction_with_behavior(TransactionBehavior::Immediate)
                .map_err(database)?;
            let head = job(&tx, scope, actor, &id)?;
            if head.state == "building" {
                transition(
                    &tx,
                    "indexed",
                    head.revision + 1,
                    Some(built.to_json_text()),
                )?;
            } else if head.state != "indexed" {
                return Err(Error::RevisionConflict);
            }
            if !guard.still_valid() {
                return Err(Error::Unauthorized);
            }
            tx.commit().map_err(database)?;
        }
        let tx = db.transaction().map_err(database)?;
        status(scope, &id, &job(&tx, scope, actor, &id)?)
    }
}

impl LifecycleBoundary for LifecycleOwner {
    fn execute(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        request: SourceRequest,
    ) -> Result<Value> {
        let principal = guard.principal();
        let role = |role| match request.operation.as_str() {
            "knowledge.source.deletion_audit" | "knowledge.source.erasure_readback" => {
                role == Role::SecurityAuditor
            }
            "knowledge.source.inspect" => matches!(role, Role::KnowledgeCurator | Role::Operator),
            "knowledge.source.reindex"
            | "knowledge.reindex.status"
            | "knowledge.reindex.run"
            | "knowledge.reindex.cancel" => role == Role::Operator,
            "knowledge.source.delete_impact"
            | "knowledge.source.purge"
            | "knowledge.source.schedule_delete"
            | "knowledge.source.undo_delete"
            | "knowledge.source.archive"
            | "knowledge.source.restore" => role == Role::KnowledgeCurator,
            _ => false,
        };
        if principal.realm != Realm::Management
            || !guard.still_valid()
            || !principal
                .grants
                .iter()
                .any(|g| g.scope == *scope && role(g.role))
        {
            return Err(Error::Unauthorized);
        }
        if request.operation == "knowledge.source.purge" {
            return self.purge(scope, guard, request);
        }
        if request.operation == "knowledge.source.erasure_readback" {
            return self.erasure_readback(scope, guard, request.fields);
        }
        if request.operation == "knowledge.source.deletion_audit" {
            return self.deletion_audit(scope, guard, request.fields);
        }
        if request.operation.starts_with("knowledge.reindex.") {
            return self.job_action(scope, guard, request);
        }
        if matches!(
            request.operation.as_str(),
            "knowledge.source.schedule_delete" | "knowledge.source.undo_delete"
        ) {
            return self.change_deletion(scope, guard, request);
        }
        let impact = request.operation == "knowledge.source.delete_impact";
        let mut db = self.open(impact)?;
        let tx = db
            .transaction_with_behavior(if impact {
                TransactionBehavior::Deferred
            } else {
                TransactionBehavior::Immediate
            })
            .map_err(database)?;
        let mut fields = request.fields;
        let binding = request_digest(scope, &principal.subject, &request.operation, &fields);
        let reference = take_text(&mut fields, "source_ref", 4096)?;
        let (kind, source) = identity(&tx, scope, &reference)?;
        let pin = publication(&tx, scope)?;
        if request.operation == "knowledge.source.delete_impact" {
            empty(&fields)?;
            return self.deletion_impact(&tx, scope, guard, &kind, &source, &pin);
        }
        let args = params![scope.tenant, scope.project, kind, source];
        let head: i64 = tx
            .query_row(
                "SELECT coalesce(max(revision),0)
            FROM knowledge_source_events
            WHERE tenant=? AND project=? AND source_kind=? AND source=?",
                args,
                |r| r.get(0),
            )
            .map_err(database)?;
        let last:Option<String>=tx.query_row("SELECT action
            FROM knowledge_source_events
            WHERE tenant=? AND project=? AND source_kind=? AND source=? AND action IN ('archive','restore')
            ORDER BY revision DESC LIMIT 1",args,|r|r.get(0)).optional().map_err(database)?;
        let archived = last.as_deref() == Some("archive");
        let windows: i64 = tx
            .query_row(
                "SELECT count(*)
            FROM knowledge_source_catalog
            WHERE tenant=? AND project=? AND source_kind=? AND source=?",
                args,
                |r| r.get(0),
            )
            .map_err(database)?;
        let mut result = Map::from([
            ("scope".into(), scope_value(scope)),
            ("source".into(), json::s(&source)),
            ("source_ref".into(), json::s(&reference)),
            ("source_kind".into(), json::s(&kind)),
            ("revision".into(), Value::Int(head)),
            (
                "state".into(),
                json::s(if archived { "archived" } else { "active" }),
            ),
            ("policy_digest".into(), json::s(&pin.policy)),
            ("windows".into(), Value::Int(windows)),
        ]);
        if request.operation == "knowledge.source.inspect" {
            let version: i64 = tx
                .pragma_query_value(None, "user_version", |r| r.get(0))
                .map_err(database)?;
            if version >= 4 {
                if let Some((revision, action, _, until)) =
                    source_deletion::latest(&tx, scope, &kind, &source)?
                {
                    result.insert("deletion_revision".into(), Value::Int(revision));
                    if action == "schedule" {
                        result.insert("state".into(), json::s("pending_deletion"));
                        result.insert("undo_until".into(), Value::Int(until));
                    }
                }
            }
            empty(&fields)?;
            result.insert("advisory".into(), Value::Bool(true));
            return Ok(Value::Obj(result));
        }
        let policy = digest(&mut fields, "policy_digest")?;
        let expected = integer(&mut fields, "expected_revision", json::MAX_SAFE_INTEGER - 1)?;
        let key = take_text(&mut fields, "idempotency_key", 64)?;
        let action = match request.operation.as_str() {
            "knowledge.source.archive" => "archive",
            "knowledge.source.restore" => "restore",
            "knowledge.source.reindex" => "reindex",
            _ => return Err(Error::InvalidRequest),
        };
        if action != "reindex" {
            let confirmation = format!("{} {source}", action.to_uppercase());
            if !request.preview && take_text(&mut fields, "confirmation", 4352)? != confirmation {
                return Err(Error::InvalidRequest);
            }
            result.insert("confirmation".into(), json::s(&confirmation));
        }
        empty(&fields)?;
        if !request.preview {
            let replay: Option<(String, String)> = tx
                .query_row(
                    "SELECT request_digest,result
                FROM knowledge_source_events
                WHERE tenant=? AND project=? AND subject=? AND request_key=?",
                    params![scope.tenant, scope.project, principal.subject, key],
                    |r| Ok((r.get(0)?, r.get(1)?)),
                )
                .optional()
                .map_err(database)?;
            if let Some((digest, receipt)) = replay {
                if digest != binding.as_str() {
                    return Err(Error::IdempotencyConflict);
                }
                if !guard.still_valid() {
                    return Err(Error::Unauthorized);
                }
                return json::parse(receipt.as_bytes()).map_err(|_| Error::Unavailable);
            }
        }
        if expected != head
            || pin.policy != policy
            || action == "archive" && archived
            || action == "restore" && !archived
        {
            return Err(Error::RevisionConflict);
        }
        result.insert("action".into(), json::s(action));
        result.insert("revision".into(), Value::Int(head + 1));
        if request.preview {
            result.insert("preview".into(), Value::Bool(true));
            return Ok(Value::Obj(result));
        }
        if action == "reindex" {
            tx.execute(
                "INSERT INTO knowledge_reindex_jobs VALUES(?,?,?,?,?,'queued',1,?,?,?,?,NULL)",
                params![
                    binding.as_str(),
                    scope.tenant,
                    scope.project,
                    reference,
                    principal.subject,
                    pin.policy,
                    pin.revision,
                    pin.digest,
                    pin.generation
                ],
            )
            .map_err(database)?;
            let copied=tx.execute("INSERT INTO knowledge_reindex_windows SELECT ?,source_ref,observed_from,observed_through
                FROM knowledge_served_windows
                WHERE tenant=? AND project=? AND source_kind=? AND source=?",
                params![binding.as_str(),scope.tenant,scope.project,kind,source]).map_err(database)?;
            if copied == 0 {
                return Err(Error::NotFound);
            }
            if copied > 128 {
                return Err(Error::LimitExceeded);
            }
            tx.execute("INSERT INTO knowledge_reindex_events(job,revision,subject,operation,at,request_digest,request_key)
                VALUES(?,1,?,'queued',unixepoch(),?,?)",
                params![binding.as_str(),principal.subject,binding.as_str(),key]).map_err(database)?;
            result.insert("job".into(), json::s(binding.as_str()));
        } else {
            result.insert(
                "state".into(),
                json::s(if action == "archive" {
                    "archived"
                } else {
                    "active"
                }),
            );
        }
        let seq: i64 = tx
            .query_row(
                "SELECT coalesce(max(seq),0)+1 FROM knowledge_source_events",
                [],
                |r| r.get(0),
            )
            .map_err(database)?;
        if seq > json::MAX_SAFE_INTEGER {
            return Err(Error::LimitExceeded);
        }
        result.insert("audit_sequence".into(), Value::Int(seq));
        result.insert("request_digest".into(), json::s(binding.as_str()));
        let outcome = Value::Obj(result);
        tx.execute(
            "INSERT INTO knowledge_source_events VALUES(?,?,?,?,?,?,?,?,unixepoch(),?,?,?)",
            params![
                seq,
                scope.tenant,
                scope.project,
                kind,
                source,
                head + 1,
                action,
                principal.subject,
                key,
                binding.as_str(),
                outcome.to_json_text()
            ],
        )
        .map_err(database)?;
        if !guard.still_valid() {
            return Err(Error::Unauthorized);
        }
        tx.commit().map_err(database)?;
        Ok(outcome)
    }
}
