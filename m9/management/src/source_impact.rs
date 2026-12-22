//! Prepare an impact preview against existing published/registered copies.
//! It conveys no destructive authority and issues no purge receipt.
use super::*;
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
};
use writ_neo4j::{Neo4jGraphPort, SqliteAuthority};

const MAX_SLOTS: usize = 32;
pub(super) const MAX_CHECKPOINT_BYTES: u64 = 64 * 1024 * 1024;

pub struct ImpactGraph {
    pub scope: writ_neo4j::Scope,
    pub db: SqliteAuthority,
    pub graph: Neo4jGraphPort,
}

#[derive(Clone, PartialEq, Eq)]
struct Slot {
    revision: u64,
    digest: String,
    generation: u64,
}
impl Slot {
    fn from_result(id: &str, raw: &str) -> Result<Self> {
        let result = json::parse(raw.as_bytes()).map_err(|_| Error::Unavailable)?;
        let field = |key| {
            result
                .get(key)
                .and_then(Value::as_str)
                .ok_or(Error::Unavailable)
        };
        if !ids::is_digest(id) || field("slot")? != &id[7..] {
            return Err(Error::Unavailable);
        }
        Ok(Self {
            revision: field("checkpoint_revision")?
                .parse()
                .map_err(|_| Error::Unavailable)?,
            digest: field("checkpoint_digest")?.to_owned(),
            generation: field("generation")?
                .parse()
                .map_err(|_| Error::Unavailable)?,
        })
    }
    fn snapshot(
        &self,
        path: &Path,
        scope: CatalogScope<'_>,
        remaining: &mut u64,
    ) -> Result<evidence_catalog::Snapshot> {
        let snapshot =
            DurableCatalog::snapshot_with_budget(path, remaining).map_err(|e| match e {
                evidence_catalog::DurableError::CheckpointLimit => Error::LimitExceeded,
                _ => Error::Unavailable,
            })?;
        if snapshot.revision() != self.revision
            || snapshot.checkpoint_digest().as_str() != self.digest
            || snapshot
                .catalog()
                .active_revision(scope)
                .map_err(|_| Error::Unavailable)?
                != Some(self.generation)
        {
            return Err(Error::RevisionConflict);
        }
        Ok(snapshot)
    }
}

pub(super) fn membership_digest(
    members: &BTreeMap<String, BTreeSet<String>>,
    exclusive: &BTreeSet<String>,
) -> Digest {
    let mut stamp = Digest::of_bytes(b"writ-source-members/1");
    for (digest, origins) in members {
        for origin in origins {
            stamp = Digest::of_bytes(
                Value::Arr(vec![
                    json::s(stamp.as_str()),
                    json::s(origin),
                    json::s(digest),
                    Value::Bool(exclusive.contains(digest)),
                ])
                .to_json_text()
                .as_bytes(),
            );
        }
    }
    stamp
}

pub(super) struct ErasurePlan {
    pub report: Value,
    pub members: BTreeMap<String, BTreeSet<String>>,
    pub exclusive: BTreeSet<String>,
    pub origins: BTreeSet<String>,
}

impl LifecycleOwner {
    /// Correlate a real, existing purge receipt with the original authenticated
    /// review, the current registered storage objects and actual Recall/Neo4j.
    /// This observation neither authorizes erasure nor creates a purge receipt.
    pub(super) fn erasure_readback(
        &self,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        mut fields: Map,
    ) -> Result<Value> {
        let purge = take_text(&mut fields, "purge_id", 256)?;
        let witness = self.deletion_audit(scope, guard, fields)?;
        let receipt = witness.get("receipt").ok_or(Error::Unavailable)?;
        let impact = witness.get("impact").ok_or(Error::Unavailable)?;
        let text = |v: &Value| v.as_str().map(str::to_owned).ok_or(Error::Unavailable);
        let get = |v: &Value, k: &str| text(v.get(k).ok_or(Error::Unavailable)?);
        let source = get(receipt, "source")?;
        let kind = get(receipt, "source_kind")?;
        let revision = receipt
            .get("deletion_revision")
            .and_then(Value::as_int)
            .ok_or(Error::Unavailable)?;
        let deadline = receipt
            .get("undo_until")
            .and_then(Value::as_int)
            .ok_or(Error::Unavailable)?;
        let slots = impact
            .get("catalog_slots")
            .and_then(Value::as_obj)
            .ok_or(Error::Unavailable)?;
        let schema = CatalogScope {
            tenant: &scope.tenant,
            project: &scope.project,
        };
        let mut db = self.open(true)?;
        let tx = db.transaction().map_err(database)?;
        if !source_deletion::latest(&tx, scope, &kind, &source)?
            .is_some_and(|(n, action, _, _)| n == revision && action == "schedule")
        {
            return Err(Error::RevisionConflict);
        }
        let now = (self.source_time)(guard)?;
        let pin = publication(&tx, scope)?;
        let version: i64 = tx
            .pragma_query_value(None, "user_version", |r| r.get(0))
            .map_err(database)?;
        let plan: Option<Value> = if version >= 5 {
            let row:Option<(String,String,String,Option<String>)>=tx.query_row("SELECT decision,plan_digest,plan,completed_evidence FROM knowledge_erasure_jobs WHERE tenant=? AND project=? AND purge_id=?",params![scope.tenant,scope.project,purge],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?,r.get(3)?))).optional().map_err(database)?;
            if let Some((decision, digest, raw, completed)) = row {
                if completed.is_none()
                    || Some(decision.as_str())
                        != witness.get("receipt_digest").and_then(Value::as_str)
                    || Digest::of_bytes(raw.as_bytes()).as_str() != digest
                {
                    return Err(Error::RevisionConflict);
                }
                Some(json::parse(raw.as_bytes()).map_err(|_| Error::Unavailable)?)
            } else {
                None
            }
        } else {
            None
        };
        let slots = if let Some(p) = &plan {
            let committed = p
                .get("slots")
                .and_then(Value::as_obj)
                .ok_or(Error::Unavailable)?;
            if committed.len() != slots.len()
                || slots.iter().any(|(name, original)| {
                    !committed
                        .get(name)
                        .is_some_and(|slot| source_purge::compatible_slot(name, original, slot))
                })
            {
                return Err(Error::RevisionConflict);
            }
            committed
        } else {
            slots
        };
        let selected = slots.get("selected").ok_or(Error::Unavailable)?;
        let committed=tx.query_row("SELECT committed_at FROM knowledge_purge_receipts WHERE tenant=? AND project=? AND purge_id=?
            AND source_kind=? AND source=? AND prior_digest=? AND checkpoint_revision=? AND checkpoint_digest=? AND generation=?
            AND committed_at>=? AND committed_at<=? AND prior_revision=? AND prior_revision<checkpoint_revision",
            params![scope.tenant,scope.project,purge,kind,source,get(selected,"original")?,pin.revision,pin.digest,pin.generation,deadline,now,selected.get("revision").and_then(Value::as_int).ok_or(Error::Unavailable)?],|r|r.get::<_,i64>(0))
            .optional().map_err(database)?.ok_or(Error::RevisionConflict)?;
        if pin.digest != get(selected, "expected")? {
            return Err(Error::RevisionConflict);
        }
        let mut origins = BTreeSet::new();
        if kind == "legacy" {
            origins.insert(source.clone());
        }
        let mut members: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
        let mut exclusive = BTreeSet::new();
        let mut shared = BTreeSet::new();
        let mut query=tx.prepare("SELECT source_ref,digest,exclusive FROM knowledge_purge_members WHERE tenant=? AND project=? AND purge_id=? ORDER BY digest,source_ref").map_err(database)?;
        let mut rows = query
            .query(params![scope.tenant, scope.project, purge])
            .map_err(database)?;
        let mut budget = MAX_CHECKPOINT_BYTES;
        while let Some(row) = rows.next().map_err(database)? {
            if !guard.still_valid() {
                return Err(Error::Unauthorized);
            }
            let origin: String = row.get(0).map_err(database)?;
            let digest: String = row.get(1).map_err(database)?;
            let unique: bool = row.get(2).map_err(database)?;
            budget = budget
                .checked_sub((origin.len() + digest.len() + 1) as u64)
                .ok_or(Error::LimitExceeded)?;
            if !ids::is_digest(&digest) || origin.is_empty() || origin.len() > 4096 {
                return Err(Error::Unavailable);
            }
            if unique {
                exclusive.insert(digest.clone());
            } else {
                shared.insert(digest.clone());
            }
            origins.insert(origin.clone());
            members.entry(digest).or_default().insert(origin);
        }
        if !exclusive.is_disjoint(&shared)
            || membership_digest(&members, &exclusive).as_str()
                != get(impact, "source_members_digest")?
        {
            return Err(Error::RevisionConflict);
        }
        let mut refs=tx.prepare("SELECT j.job FROM knowledge_import_jobs j LEFT JOIN knowledge_refresh_roots r USING(job)
            WHERE j.tenant=? AND j.project=? AND j.source=? AND coalesce(r.source_kind,'import')=? AND j.state='indexed' LIMIT 33").map_err(database)?;
        for id in refs
            .query_map(params![scope.tenant, scope.project, source, kind], |r| {
                r.get::<_, String>(0)
            })
            .map_err(database)?
        {
            let id = id.map_err(database)?;
            if !ids::is_digest(&id) {
                return Err(Error::Unavailable);
            }
            origins.insert(format!("import/{id}"));
        }
        if origins.is_empty() || origins.len() > MAX_SLOTS {
            return Err(Error::LimitExceeded);
        }
        let live = self
            .catalog
            .as_deref()
            .filter(|p| p.is_absolute())
            .ok_or(Error::Unavailable)?
            .canonicalize()
            .map_err(|_| Error::Unavailable)?;
        let mut registered = BTreeMap::from([(live.clone(), "selected".to_owned())]);
        let mut registered_jobs=tx.prepare("SELECT job FROM knowledge_import_jobs WHERE tenant=?1 AND project=?2 AND state='indexed'
            UNION ALL SELECT job FROM knowledge_reindex_jobs WHERE tenant=?1 AND project=?2 AND state='indexed' LIMIT 33").map_err(database)?;
        for (idx, id) in registered_jobs
            .query_map(params![scope.tenant, scope.project], |r| {
                r.get::<_, String>(0)
            })
            .map_err(database)?
            .enumerate()
        {
            let id = id.map_err(database)?;
            if idx >= MAX_SLOTS || !ids::is_digest(&id) {
                return Err(Error::LimitExceeded);
            }
            let root = self.stages.as_deref().ok_or(Error::Unavailable)?;
            private_directory(root)?;
            let path = root.join(&id[7..]);
            private_directory(&path)?;
            let path = path.canonicalize().map_err(|_| Error::Unavailable)?;
            registered.entry(path).or_insert(id[7..].into());
        }
        if registered.len() != slots.len() || slots.len() > MAX_SLOTS {
            return Err(Error::RevisionConflict);
        }
        let archive = if let Some(pin) = plan.as_ref().and_then(|p| p.get("decision_archive")) {
            let owner = source_deletion::Authority::open("archive")?;
            let proof =
                source_decision_archive::verify(&owner, scope, &origins, guard, Some(pin), now)?;
            Some((owner, proof))
        } else {
            None
        };
        let mut locks = Vec::new();
        let mut remaining = MAX_CHECKPOINT_BYTES;
        for (path, label) in registered {
            let expected = get(
                slots.get(&label).ok_or(Error::RevisionConflict)?,
                "expected",
            )?;
            let (lock, image) = DurableCatalog::fenced_snapshot_with_budget(&path, &mut remaining)
                .map_err(|_| Error::Unavailable)?;
            locks.push(lock);
            if image.checkpoint_digest().as_str() != expected {
                return Err(Error::RevisionConflict);
            }
            if path == live
                && (image.revision() != pin.revision as u64
                    || image
                        .catalog()
                        .active_revision(schema)
                        .map_err(|_| Error::Unavailable)?
                        != Some(pin.generation as u64))
            {
                return Err(Error::RevisionConflict);
            }
            let residual = image
                .catalog()
                .source_members(schema, &origins)
                .map_err(|_| Error::Unavailable)?;
            if residual
                .iter()
                .any(|(digest, r)| !r.origins.is_empty() || exclusive.contains(digest))
            {
                return Err(Error::RevisionConflict);
            }
        }
        let graph = self.impact_graph.as_ref().ok_or(Error::Unavailable)?;
        if graph.scope.tenant != scope.tenant || graph.scope.project != scope.project {
            return Err(Error::NotFound);
        }
        let runtime = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .map_err(|_| Error::Unavailable)?;
        let readback = runtime
            .block_on(
                graph
                    .graph
                    .source_deletion_impact(&graph.db, &origins, &members, &exclusive, now),
            )
            .map_err(crate::recall::map)?;
        if readback["graph_edges"].as_u64() != Some(0)
            || readback["stored_edges"].as_u64() != Some(0)
            || readback["dependent_revisions"].as_u64() != readback["reviewed_revisions"].as_u64()
        {
            return Err(Error::RevisionConflict);
        }
        if !guard.still_valid() {
            return Err(Error::Unauthorized);
        }
        Ok(json::obj([
            ("advisory", Value::Bool(true)),
            ("scope", scope_value(scope)),
            ("source", json::s(&source)),
            ("purge_id", json::s(&purge)),
            ("catalogs", Value::Int(locks.len() as i64)),
            ("committed_at", Value::Int(committed)),
            (
                "decision_archive",
                archive
                    .as_ref()
                    .map(|(_, v)| v.clone())
                    .unwrap_or(Value::Null),
            ),
            (
                "original_decision",
                witness
                    .get("receipt_digest")
                    .cloned()
                    .ok_or(Error::Unavailable)?,
            ),
            (
                "recall",
                json::parse(readback.to_string().as_bytes()).map_err(|_| Error::Unavailable)?,
            ),
        ]))
    }

    pub(super) fn deletion_impact(
        &self,
        tx: &Transaction<'_>,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        kind: &str,
        source: &str,
        pin: &Publication,
    ) -> Result<Value> {
        Ok(self
            .erasure_plan(tx, scope, guard, kind, source, pin)?
            .report)
    }

    pub(super) fn erasure_plan(
        &self,
        tx: &Transaction<'_>,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        kind: &str,
        source: &str,
        pin: &Publication,
    ) -> Result<ErasurePlan> {
        let graph = self.impact_graph.as_ref().ok_or(Error::Unavailable)?;
        if graph.scope.tenant != scope.tenant || graph.scope.project != scope.project {
            return Err(Error::NotFound);
        }
        let check_grant = || {
            if guard.still_valid() {
                Ok(())
            } else {
                Err(Error::Unauthorized)
            }
        };
        let mut origins = BTreeSet::new();
        if kind == "legacy" {
            origins.insert(source.to_owned());
        }
        let mut query=tx.prepare("SELECT j.job FROM knowledge_import_jobs j LEFT JOIN knowledge_refresh_roots r USING(job)
            WHERE j.tenant=? AND j.project=? AND j.source=? AND coalesce(r.source_kind,'import')=? AND j.state='indexed'").map_err(database)?;
        for row in query
            .query_map(params![scope.tenant, scope.project, source, kind], |r| {
                r.get::<_, String>(0)
            })
            .map_err(database)?
        {
            check_grant()?;
            if origins.len() >= MAX_SLOTS {
                return Err(Error::LimitExceeded);
            }
            let id = row.map_err(database)?;
            if !ids::is_digest(&id) {
                return Err(Error::Unavailable);
            }
            origins.insert(format!("import/{id}"));
        }
        let live = self
            .catalog
            .as_deref()
            .filter(|p| p.is_absolute())
            .ok_or(Error::Unavailable)?
            .canonicalize()
            .map_err(|_| Error::Unavailable)?;
        let selected = Slot {
            revision: pin.revision.try_into().map_err(|_| Error::Unavailable)?,
            digest: pin.digest.clone(),
            generation: pin.generation.try_into().map_err(|_| Error::Unavailable)?,
        };
        let mut slots = BTreeMap::from([(live.clone(), selected)]);
        let schema_version: i64 = tx
            .pragma_query_value(None, "user_version", |r| r.get(0))
            .map_err(database)?;
        let mut query=tx.prepare("SELECT job,result FROM knowledge_import_jobs WHERE tenant=?1 AND project=?2 AND state='indexed'
            UNION ALL SELECT job,result FROM knowledge_reindex_jobs WHERE tenant=?1 AND project=?2 AND state='indexed'").map_err(database)?;
        for (index, row) in query
            .query_map(params![scope.tenant, scope.project], |r| {
                Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?))
            })
            .map_err(database)?
            .enumerate()
        {
            check_grant()?;
            if index >= MAX_SLOTS {
                return Err(Error::LimitExceeded);
            }
            let (job, result) = row.map_err(database)?;
            let mut slot = Slot::from_result(&job, &result)?;
            if schema_version >= 5 {
                if let Some(overlay)=tx.query_row("SELECT revision,digest,generation FROM knowledge_erasure_slots WHERE tenant=? AND project=? AND slot=?",params![scope.tenant,scope.project,&job[7..]],|r| Ok((r.get::<_,i64>(0)?,r.get::<_,String>(1)?,r.get::<_,i64>(2)?))).optional().map_err(database)? {
                    slot=Slot{revision:overlay.0.try_into().map_err(|_|Error::Unavailable)?,digest:overlay.1,generation:overlay.2.try_into().map_err(|_|Error::Unavailable)?};
                }
            }
            let root = self.stages.as_deref().ok_or(Error::Unavailable)?;
            private_directory(root)?;
            let path = root.join(&job[7..]);
            private_directory(&path)?;
            if slots
                .insert(
                    path.canonicalize().map_err(|_| Error::Unavailable)?,
                    slot.clone(),
                )
                .is_some_and(|previous| previous != slot)
            {
                return Err(Error::RevisionConflict);
            }
        }
        let catalog_scope = CatalogScope {
            tenant: &scope.tenant,
            project: &scope.project,
        };
        if slots.len() > MAX_SLOTS {
            return Err(Error::LimitExceeded);
        }
        let mut remaining = MAX_CHECKPOINT_BYTES;
        let mut replacements = Vec::new();
        let mut catalog_slots = Map::new();
        let mut inventory: BTreeMap<String, (evidence_catalog::SourceMember, u64)> =
            BTreeMap::new();
        for (path, pin) in &slots {
            check_grant()?;
            let image = pin.snapshot(path, catalog_scope, &mut remaining)?;
            check_grant()?;
            let records = image
                .catalog()
                .source_members(catalog_scope, &origins)
                .map_err(|_| Error::Unavailable)?;
            let prepared = image
                .prepare_erasure_checkpoint(catalog_scope, &origins, *path == live)
                .map_err(|_| Error::Unavailable)?;
            let after = if let Some((_, digest)) = prepared {
                replacements.push(json::obj([
                    ("original", json::s(&pin.digest)),
                    ("replacement", json::s(digest.as_str())),
                ]));
                digest.to_string()
            } else {
                pin.digest.clone()
            };
            let name = if *path == live {
                "selected"
            } else {
                path.file_name()
                    .and_then(|n| n.to_str())
                    .ok_or(Error::Unavailable)?
            };
            catalog_slots.insert(
                name.into(),
                json::obj([
                    ("original", json::s(&pin.digest)),
                    (
                        "generation",
                        Value::Int(pin.generation.try_into().map_err(|_| Error::Unavailable)?),
                    ),
                    (
                        "revision",
                        Value::Int(pin.revision.try_into().map_err(|_| Error::Unavailable)?),
                    ),
                    ("expected", json::s(&after)),
                    (
                        "has_source",
                        Value::Bool(records.values().any(|r| !r.origins.is_empty())),
                    ),
                ]),
            );
            for (digest, record) in records {
                check_grant()?;
                use std::collections::btree_map::Entry;
                match inventory.entry(digest) {
                    Entry::Vacant(entry) => {
                        entry.insert((record, 1));
                    }
                    Entry::Occupied(mut entry) => {
                        let (previous, copies) = entry.get_mut();
                        previous.origins.extend(record.origins);
                        previous.shared |= record.shared;
                        *copies += 1;
                    }
                }
            }
        }
        let mut members = BTreeMap::new();
        let mut exclusive = BTreeSet::new();
        let mut chunks_bytes = 0u64;
        let mut copies = 0u64;
        for (digest, (record, count)) in inventory {
            check_grant()?;
            if !record.origins.is_empty() {
                chunks_bytes += record.bytes as u64;
                copies += count;
                if !record.shared {
                    exclusive.insert(digest.clone());
                }
                members.insert(digest, record.origins);
            }
        }
        // Commit every source/digest pair, including ownership of shared content.
        // Keep the public response bounded independently of the number of members.
        let stamp = membership_digest(&members, &exclusive);
        let at = (self.source_time)(guard)?;
        let runtime = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .map_err(|_| Error::Unavailable)?;
        let affected = runtime
            .block_on(
                graph
                    .graph
                    .source_deletion_impact(&graph.db, &origins, &members, &exclusive, at),
            )
            .map_err(crate::recall::map)?;
        if !guard.still_valid() {
            return Err(Error::Unauthorized);
        }
        let report = json::obj([
            ("advisory", Value::Bool(true)),
            ("scope", scope_value(scope)),
            ("source", json::s(source)),
            ("policy_digest", json::s(&pin.policy)),
            ("selected_checkpoint", json::s(&pin.digest)),
            ("source_members_digest", json::s(stamp.as_str())),
            ("registered_catalogs", Value::Int(slots.len() as i64)),
            ("catalog_replacements", Value::Arr(replacements)),
            ("catalog_slots", Value::Obj(catalog_slots)),
            (
                "chunk_copies",
                Value::Int(copies.try_into().map_err(|_| Error::LimitExceeded)?),
            ),
            ("chunks", Value::Int(members.len() as i64)),
            (
                "shared_chunks",
                Value::Int((members.len() - exclusive.len()) as i64),
            ),
            (
                "chunk_bytes",
                Value::Int(chunks_bytes.try_into().map_err(|_| Error::LimitExceeded)?),
            ),
            (
                "recall",
                json::parse(affected.to_string().as_bytes()).map_err(|_| Error::Unavailable)?,
            ),
        ]);
        Ok(ErasurePlan {
            report,
            members,
            exclusive,
            origins,
        })
    }
}
