//! Prepare an impact preview against existing published/registered copies.
//! It conveys no destructive authority and issues no purge receipt.
use super::*;
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
};
use writ_neo4j::{Neo4jGraphPort, SqliteAuthority};

const MAX_SLOTS: usize = 32;
const MAX_CHECKPOINT_BYTES: u64 = 64 * 1024 * 1024;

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

impl LifecycleOwner {
    pub(super) fn deletion_impact(
        &self,
        tx: &Transaction<'_>,
        scope: &Scope,
        guard: &dyn PinnedPrincipal,
        kind: &str,
        source: &str,
        pin: &Publication,
    ) -> Result<Value> {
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
        let mut slots = BTreeMap::from([(live, selected)]);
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
            let slot = Slot::from_result(&job, &result)?;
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
            if let Some((_, digest)) = image
                .prepare_source_erasure(catalog_scope, &origins)
                .map_err(|_| Error::Unavailable)?
            {
                replacements.push(json::obj([
                    ("original", json::s(&pin.digest)),
                    ("replacement", json::s(digest.as_str())),
                ]));
            }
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
        let mut stamp = Digest::of_bytes(b"writ-source-members/1");
        for (digest, origins) in &members {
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
        let at = crate::recall::now(guard).map_err(crate::recall::map)?;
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
        Ok(json::obj([
            ("advisory", Value::Bool(true)),
            ("scope", scope_value(scope)),
            ("source", json::s(source)),
            ("policy_digest", json::s(&pin.policy)),
            ("selected_checkpoint", json::s(&pin.digest)),
            ("source_members_digest", json::s(stamp.as_str())),
            ("registered_catalogs", Value::Int(slots.len() as i64)),
            ("catalog_replacements", Value::Arr(replacements)),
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
        ]))
    }
}
