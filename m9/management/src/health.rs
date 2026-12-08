//! Curator view of scoped source health and evidence-linked conflict decisions.
use crate::{
    imports::{database, digest, empty, integer, take_text},
    knowledge::KnowledgeReader,
};
use rusqlite::{
    params, Connection, OpenFlags, OptionalExtension, Transaction, TransactionBehavior,
};
use std::{
    path::PathBuf,
    time::{Duration, Instant},
};
use writ_kernel::json::{self, Digest, Map, Value};
use writ_policy_management_lab::{
    knowledge::{HealthBoundary, KnowledgeBoundary, ProvenancePage, SourceRequest},
    Error, PinnedPrincipal, Realm, Result, Role, Scope,
};

pub struct HealthOwner {
    pub policy: PathBuf,
    pub catalog: Option<PathBuf>,
}

struct Class {
    name: &'static str,
    view: &'static str,
    columns: &'static [&'static str],
    order: &'static str,
}
const CLASSES: [Class; 4] = [
    Class {
        name: "conflicts",
        view: "knowledge_open_conflicts",
        columns: &[
            "conflict",
            "revision",
            "left_digest",
            "right_digest",
            "reason",
            "subject",
            "at",
        ],
        order: "conflict",
    },
    Class {
        name: "duplicates",
        view: "knowledge_duplicate_chunks",
        columns: &["digest", "occurrences"],
        order: "digest",
    },
    Class {
        name: "stale",
        view: "knowledge_stale_sources",
        columns: &[
            "job",
            "source",
            "source_version",
            "started",
            "observed_from",
        ],
        order: "job",
    },
    Class {
        name: "index_failures",
        view: "knowledge_current_index_failures",
        columns: &["job", "source", "source_version", "error", "at"],
        order: "job",
    },
];
const DUPLICATE_MEMBERS: Class = Class {
    name: "duplicate_members",
    view: "knowledge_import_chunks c JOIN knowledge_import_jobs j USING(job)",
    columns: &[
        "j.job",
        "j.source",
        "j.source_version",
        "c.path",
        "c.offset",
        "c.byte_count",
    ],
    order: "j.job,c.path,c.offset",
};

fn scope_value(scope: &Scope) -> Value {
    json::obj([
        ("tenant", json::s(&scope.tenant)),
        ("project", json::s(&scope.project)),
    ])
}
fn dashboard(tx: &Transaction<'_>, scope: &Scope, mut fields: Map) -> Result<Value> {
    let name = if fields.contains_key("class") {
        Some(take_text(&mut fields, "class", 32)?)
    } else {
        None
    };
    let limit = if fields.contains_key("limit") {
        integer(&mut fields, "limit", 50)?
    } else {
        10
    };
    if limit == 0 {
        return Err(Error::InvalidRequest);
    }
    let member = if fields.contains_key("digest") {
        Some(digest(&mut fields, "digest")?)
    } else {
        None
    };
    if member.is_some() && name.as_deref() != Some("duplicates") {
        return Err(Error::InvalidRequest);
    }
    let offset = if fields.contains_key("offset") {
        integer(&mut fields, "offset", json::MAX_SAFE_INTEGER)?
    } else {
        0
    };
    let prior = if fields.contains_key("selection_digest") {
        Some(digest(&mut fields, "selection_digest")?)
    } else {
        None
    };
    if (offset != 0) != prior.is_some() || offset != 0 && name.is_none() {
        return Err(Error::InvalidRequest);
    }
    empty(&fields)?;
    if name
        .as_ref()
        .is_some_and(|name| !CLASSES.iter().any(|c| c.name == name))
    {
        return Err(Error::InvalidRequest);
    }
    let pair = params![scope.tenant, scope.project];
    let fingerprint: String=tx.query_row(
        "SELECT printf('%lld/%lld/%lld/%lld',
            coalesce((SELECT max(seq) FROM knowledge_import_audit WHERE tenant=?1 AND project=?2),0),
            coalesce((SELECT max(seq) FROM knowledge_conflict_events WHERE tenant=?1 AND project=?2),0),
            coalesce((SELECT max(f.seq) FROM knowledge_index_failures f JOIN knowledge_import_jobs j USING(job) WHERE j.tenant=?1 AND j.project=?2),0),
            coalesce((SELECT revision FROM knowledge_window_changes WHERE tenant=?1 AND project=?2),0))",
        pair,|row|row.get(0)).map_err(database)?;
    let stamp = Digest::of_bytes(
        json::obj([
            ("contract", json::s("knowledge-health/1")),
            ("scope", scope_value(scope)),
            ("revisions", json::s(&fingerprint)),
            ("class", name.as_deref().map_or(Value::Null, json::s)),
            ("digest", member.as_deref().map_or(Value::Null, json::s)),
        ])
        .to_json_text()
        .as_bytes(),
    );
    if prior.is_some_and(|value| value != stamp.as_str()) {
        return Err(Error::RevisionConflict);
    }
    let mut sections = Map::new();
    for class in &CLASSES {
        if name.as_deref().is_some_and(|v| v != class.name) {
            continue;
        }
        let (display, filter) = if member.is_some() {
            (&DUPLICATE_MEMBERS,"j.tenant=?1 AND j.project=?2 AND j.state='indexed' AND c.digest=?3 AND EXISTS (
                SELECT 1 FROM knowledge_duplicate_chunks d WHERE d.tenant=j.tenant AND d.project=j.project AND d.digest=c.digest)")
        } else {
            (class, "tenant=?1 AND project=?2 AND ?3 IS NULL")
        };
        let from = format!("FROM {} WHERE {filter}", display.view);
        let count: i64 = tx
            .query_row(
                &format!("SELECT count(*) {from}"),
                params![scope.tenant, scope.project, member],
                |r| r.get(0),
            )
            .map_err(database)?;
        if offset > 0 && offset >= count {
            return Err(Error::InvalidRequest);
        }
        let sql = format!(
            "SELECT {} {from} ORDER BY {} LIMIT ?4 OFFSET ?5",
            display.columns.join(","),
            display.order
        );
        let mut stmt = tx.prepare(&sql).map_err(database)?;
        let mut rows = stmt
            .query(params![scope.tenant, scope.project, member, limit, offset])
            .map_err(database)?;
        let mut items = Vec::new();
        while let Some(row) = rows.next().map_err(database)? {
            let mut item = Map::new();
            for (index, column) in display.columns.iter().enumerate() {
                let value = match row.get_ref(index).map_err(database)? {
                    rusqlite::types::ValueRef::Text(bytes) => {
                        json::s(std::str::from_utf8(bytes).map_err(|_| Error::Unavailable)?)
                    }
                    rusqlite::types::ValueRef::Integer(number) => Value::Int(number),
                    _ => return Err(Error::Unavailable),
                };
                item.insert(
                    column.rsplit('.').next().unwrap_or(column).to_string(),
                    value,
                );
            }
            items.push(Value::Obj(item));
        }
        let end = offset + items.len() as i64;
        sections.insert(
            class.name.to_string(),
            json::obj([
                ("count", Value::Int(count)),
                ("items", Value::Arr(items)),
                (
                    "next_offset",
                    if end < count {
                        Value::Int(end)
                    } else {
                        Value::Null
                    },
                ),
            ]),
        );
    }
    Ok(json::obj([
        ("advisory", Value::Bool(true)),
        ("scope", scope_value(scope)),
        ("sections", Value::Obj(sections)),
        ("selection_digest", json::s(stamp.as_str())),
    ]))
}

impl HealthOwner {
    fn conflict(
        &self,
        tx: &Transaction<'_>,
        scope: &Scope,
        subject: &str,
        request: SourceRequest,
    ) -> Result<Value> {
        let binding = Digest::of_bytes(
            json::obj([
                ("operation", json::s(&request.operation)),
                ("scope", scope_value(scope)),
                ("subject", json::s(subject)),
                ("fields", Value::Obj(request.fields.clone())),
            ])
            .to_json_text()
            .as_bytes(),
        );
        let mut fields = request.fields;
        let left = digest(&mut fields, "left_digest")?;
        let right = digest(&mut fields, "right_digest")?;
        if left == right {
            return Err(Error::InvalidRequest);
        }
        let (left, right) = if left < right {
            (left, right)
        } else {
            (right, left)
        };
        let expected = integer(&mut fields, "expected_revision", json::MAX_SAFE_INTEGER - 1)?;
        let key = take_text(&mut fields, "idempotency_key", 64)?;
        let reason = take_text(&mut fields, "reason", 512)?;
        empty(&fields)?;
        let id = Digest::of_bytes(
            json::obj([
                ("scope", scope_value(scope)),
                ("left", json::s(&left)),
                ("right", json::s(&right)),
            ])
            .to_json_text()
            .as_bytes(),
        );
        let receipt = |seq, revision| {
            json::obj([
                ("scope", scope_value(scope)),
                ("conflict", json::s(id.as_str())),
                ("revision", Value::Int(revision)),
                ("audit_sequence", Value::Int(seq)),
                ("request_digest", json::s(binding.as_str())),
            ])
        };
        if !request.preview {
            let existing:Option<(String,i64,i64)>=tx.query_row("SELECT request_digest,seq,revision FROM knowledge_conflict_events WHERE tenant=? AND project=? AND subject=? AND request_key=?",
                params![scope.tenant,scope.project,subject,key],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?))).optional().map_err(database)?;
            if let Some((prior, seq, revision)) = existing {
                if prior != binding.as_str() {
                    return Err(Error::IdempotencyConflict);
                }
                return Ok(receipt(seq, revision));
            }
        }
        let head:Option<(i64,String,String,String)>=tx.query_row("SELECT revision,action,policy_digest,checkpoint_digest FROM knowledge_conflict_events WHERE tenant=? AND project=? AND conflict=? ORDER BY revision DESC LIMIT 1",
            params![scope.tenant,scope.project,id.as_str()],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?,r.get(3)?))).optional().map_err(database)?;
        if expected != head.as_ref().map_or(0, |h| h.0) {
            return Err(Error::RevisionConflict);
        }
        let open = request.operation == "knowledge.conflict.open";
        if head.as_ref().is_some_and(|h| h.1 == "open") == open {
            return Err(Error::RevisionConflict);
        }
        let (policy, checkpoint) = if open {
            let reader = KnowledgeReader {
                directory: self.catalog.clone().ok_or(Error::Unavailable)?,
                policy: self.policy.clone(),
            };
            let verify = |id: &str| {
                reader.provenance(
                    scope,
                    ProvenancePage {
                        digest: id.to_owned(),
                        limit: 1,
                        offset: 0,
                        selection: None,
                    },
                )
            };
            let first = verify(&left)?;
            let second = verify(&right)?;
            let field = |value: &Value, key| {
                value
                    .get(key)
                    .and_then(Value::as_str)
                    .map(str::to_owned)
                    .ok_or(Error::Unavailable)
            };
            let policy = field(&first, "policy_digest")?;
            let checkpoint = field(&first, "checkpoint_digest")?;
            if policy != field(&second, "policy_digest")?
                || checkpoint != field(&second, "checkpoint_digest")?
            {
                return Err(Error::RevisionConflict);
            }
            (policy, checkpoint)
        } else {
            let (_, _, policy, checkpoint) = head.ok_or(Error::RevisionConflict)?;
            (policy, checkpoint)
        };
        let action = if open { "open" } else { "resolve" };
        if request.preview {
            return Ok(json::obj([
                ("preview", Value::Bool(true)),
                ("scope", scope_value(scope)),
                ("action", json::s(action)),
                ("left_digest", json::s(&left)),
                ("right_digest", json::s(&right)),
                ("reason", json::s(&reason)),
                ("revision", Value::Int(expected + 1)),
            ]));
        }
        tx.execute("INSERT INTO knowledge_conflict_events(tenant,project,conflict,revision,action,left_digest,right_digest,reason,subject,at,checkpoint_digest,policy_digest,request_key,request_digest)
            VALUES(?,?,?,?,?,?,?,?,?,unixepoch(),?,?,?,?)",params![scope.tenant,scope.project,id.as_str(),expected+1,action,left,right,reason,subject,checkpoint,policy,key,binding.as_str()]).map_err(database)?;
        Ok(receipt(tx.last_insert_rowid(), expected + 1))
    }
}

impl HealthBoundary for HealthOwner {
    fn execute(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        request: SourceRequest,
    ) -> Result<Value> {
        let principal = guard.principal();
        if principal.realm != Realm::Management
            || !guard.still_valid()
            || !principal
                .grants
                .iter()
                .any(|g| g.scope == *scope && g.role == Role::KnowledgeCurator)
        {
            return Err(Error::Unauthorized);
        }
        if !self.policy.is_absolute() {
            return Err(Error::Unavailable);
        }
        let observation = request.operation == "knowledge.health" || request.preview;
        let flags = if observation {
            OpenFlags::SQLITE_OPEN_READ_ONLY
        } else {
            OpenFlags::SQLITE_OPEN_READ_WRITE
        };
        let mut db =
            Connection::open_with_flags(&self.policy, flags | OpenFlags::SQLITE_OPEN_NOFOLLOW)
                .map_err(database)?;
        db.busy_timeout(Duration::from_millis(500))
            .map_err(database)?;
        db.execute_batch("PRAGMA trusted_schema=OFF; PRAGMA synchronous=FULL")
            .map_err(database)?;
        let began = Instant::now();
        db.progress_handler(1000, Some(move || began.elapsed() > Duration::from_secs(5)))
            .map_err(database)?;
        let tx = db
            .transaction_with_behavior(if observation {
                TransactionBehavior::Deferred
            } else {
                TransactionBehavior::Immediate
            })
            .map_err(database)?;
        let (app,version,mode):(i64,i64,String)=tx.query_row("SELECT application_id,user_version,journal_mode FROM pragma_application_id,pragma_user_version,pragma_journal_mode",[],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?))).map_err(database)?;
        if app != 1464553521
            || !matches!(version, 2 | 3)
            || !matches!(mode.as_str(), "delete" | "persist" | "truncate")
        {
            return Err(Error::Unavailable);
        }
        let value = if request.operation == "knowledge.health" {
            dashboard(&tx, scope, request.fields)?
        } else {
            self.conflict(&tx, scope, &principal.subject, request)?
        };
        if !guard.still_valid() {
            return Err(Error::Unauthorized);
        }
        tx.commit().map_err(database)?;
        Ok(value)
    }
}
